"""Fetcher + Renderer (runs in Colab: colab/render.ipynb).

For every Batch row with approved = yes that isn't rendered yet:
  1. Fetch: yt-dlp downloads ONLY that clip's section (start_s-end_s), max 1080p.
  2. Transcribe: faster-whisper word timestamps (model from Hugging Face; GPU if present).
  3. Render: 9:16 (blurred background + zoomed gameplay), brand template from
     templates/<brand>.json: top title label, hook text (first 2.5 s), word-chunk captions
     with keyword highlight, creator credit, loudness normalised.
  4. Save to Google Drive: <output_dir>/<date>/<brand>/<batch_id>.mp4 and .txt with
     title / description / hashtags to paste when posting.
Batch columns updated: fetch_status, render_status, output_path, rendered_at,
template_version. Safe to re-run: finished rows are skipped, failed rows are retried.

Skill test (env CLIPPER_TEST_SKILLS, e.g. "deadair,memesfx"; notebook cell 5 TEST_SKILLS): a new skill
stays off until the owner has seen it on real clips. The newest approved clips (CLIPPER_MAX_CLIPS,
default 3) are rendered twice, without and with the skills, into <output_dir>/_skill_tests/<day>/
<batch_id>__base.mp4 and __<skills>.mp4. The Batch tab is not touched and nothing gets posted.
Use skills once (env CLIPPER_USE_SKILLS; notebook cell 5 USE_SKILLS): a normal render with those skills
switched on for every clip of this run only (settings stay as they are).

Run (Colab):  from agents import render_batch; render_batch.main()
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from lib import hinglish, reframe
from lib import style as clip_style
from lib import edits, render, sheets
from lib.styles import music_pick
from lib import stickers as sticker_fx
from lib import flashes
from lib import newstyle
from lib.config import load_rules, load_settings
from lib.schema import TABS

TAB = "Batch"
YES = {"yes", "y", "✅", "ok", "true"}
FORMAT = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080][vcodec!=none]/bv*+ba/b[vcodec!=none]"


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _batch_day(row):
    try:
        return date.fromisoformat(str(row.get("batch_id"))[:10])
    except ValueError:
        return date.min


def to_render(rows, limit, max_age_days=None, today=None, rerender=()):
    """Approved, not-yet-rendered rows, NEWEST batch first (trends fade fast). Rows from batches
    older than max_age_days are skipped (stale moments are not worth a render or a post).
    `rerender` (env CLIPPER_RERENDER, notebook cell 5 RERENDER): these batch_ids are rendered again
    even when done or older (owner's fix-ups); then ONLY they are rendered."""
    today = today or datetime.now(timezone.utc).date()
    if rerender:
        want = set(rerender)
        return [r for r in rows if r.get("batch_id") in want][:limit]
    out = []
    for r in rows:
        if str(r.get("approved", "")).strip().lower() not in YES:
            continue
        if r.get("render_status") == "done" or not r.get("batch_id"):
            continue
        if max_age_days is not None:
            day = _batch_day(r)
            if day != date.min and (today - day).days > max_age_days:
                continue
        out.append(r)
    out.sort(key=_batch_day, reverse=True)  # newest day first; row order kept within a day (stable sort)
    return out[:limit]


def ytdlp_cmd(row, out_path, js_runtime=None):
    start, end = int(_f(row["start_s"])), int(_f(row["end_s"]))
    cmd = [sys.executable, "-m", "yt_dlp", "-f", FORMAT, "--download-sections", f"*{start}-{end}",
           "--force-keyframes-at-cuts", "--merge-output-format", "mp4", "--no-playlist",
           "--no-warnings", "--no-progress", "-o", str(out_path)]
    if js_runtime:
        cmd += ["--js-runtimes", js_runtime]
    cmd += cookie_args()
    cmd.append(f"https://www.youtube.com/watch?v={row['video_id']}")
    return cmd


BOT_CHECK = "confirm you"   # "Sign in to confirm you're not a bot"


def cookie_args():
    """--cookies <file> when YTDLP_COOKIES points to an existing cookies.txt (Colab copies it from Drive)."""
    path = os.environ.get("YTDLP_COOKIES", "")
    return ["--cookies", path] if path and os.path.exists(path) else []


def is_bot_block(text):
    return BOT_CHECK in (text or "") and "bot" in (text or "")


CLIPS = "clips"   # 4 Dec (owner): clips + previews live in <output_dir>/clips/, the one folder shared by link
                  # (so Claude can download and watch them); cookies.txt etc. stay private in <output_dir>


def output_paths(output_dir, row, day):
    folder = Path(output_dir) / CLIPS / day / row["brand"]
    return folder / f"{row['batch_id']}.mp4", folder / f"{row['batch_id']}.txt"


def words_from_segments(segments):
    words = []
    for seg in segments:
        for w in (getattr(seg, "words", None) or []):
            if w.word.strip():
                words.append({"word": w.word.strip(), "start": float(w.start), "end": float(w.end)})
    return words


def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,width,height:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    d = json.loads(p.stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), {})
    has_audio = any(s["codec_type"] == "audio" for s in d["streams"])
    if not v:
        raise ValueError("source file has no video stream")
    return int(v["width"]), int(v["height"]), float(d["format"]["duration"]), has_audio


GPU_ERRORS = ("libcublas", "libcudnn", "cuda", "cublas", "cudnn", "ctranslate2")


def preload_cuda_libs():
    """Best effort: load the pip-installed CUDA 12 libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12)
    so CTranslate2 finds libcublas.so.12 on Colab. Returns the libraries that were loaded."""
    import ctypes
    import glob
    import site
    loaded = []
    roots = list(site.getsitepackages()) + [site.getusersitepackages()]
    for name in ("cublas", "cudnn"):
        for root in roots:
            for so in sorted(glob.glob(f"{root}/nvidia/{name}/lib/lib*.so*")):
                try:
                    ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
                    loaded.append(Path(so).name)
                except OSError:
                    pass
    return loaded


def is_gpu_error(exc):
    return any(k in str(exc).lower() for k in GPU_ERRORS)


SOUNDS = []          # Sounds tab rows (main reads them once): a song name for each clip's .txt
HINDI_AS = ("ur",)   # Whisper languages that are really our Hindi streamers: transcribe again as Hindi


class Transcriber:
    """Whisper word timestamps. Uses the GPU when it works; if the GPU is missing a library
    (Colab: "libcublas.so.12 is not found") it switches to the CPU once and carries on."""

    def __init__(self, size):
        self.size = size
        try:
            import torch
            cuda = torch.cuda.is_available()
        except ImportError:
            cuda = False
        if cuda:
            try:
                print("CUDA libraries preloaded:", ", ".join(preload_cuda_libs()) or "none found")
            except Exception as e:  # never block the render on this
                print(f"note: CUDA preload skipped: {e}")
        self.device = "cuda" if cuda else "cpu"
        self.model = self._load(self.device)

    def _load(self, device):
        from faster_whisper import WhisperModel
        model = WhisperModel(self.size, device=device, compute_type="float16" if device == "cuda" else "int8")
        print(f"Whisper '{self.size}' on {'GPU' if device == 'cuda' else 'CPU'}")
        return model

    def _run(self, audio):
        segments, info = self.model.transcribe(audio, word_timestamps=True, vad_filter=True)
        words, lang = words_from_segments(list(segments)), info.language   # list(): errors surface here
        if lang in HINDI_AS:   # spoken Hindi heard as Urdu: Urdu script showed as boxes (29 Nov clip 04)
            segments, _ = self.model.transcribe(audio, word_timestamps=True, vad_filter=True, language="hi")
            words, lang = words_from_segments(list(segments)), "hi"
        return words, lang

    def words(self, path):
        # Decode with ffmpeg ourselves: faster-whisper's own decoder (PyAV) breaks when Colab
        # ships a newer PyAV ("open() got an unexpected keyword argument 'metadata_errors'").
        audio = load_audio(path)
        if audio.size == 0:
            return [], ""
        try:
            return self._run(audio)
        except Exception as e:
            if self.device != "cuda" or not is_gpu_error(e):
                raise
            print(f"GPU failed ({str(e)[:100]}); switching to CPU for the rest of this run.")
            self.device = "cpu"
            self.model = self._load("cpu")
            return self._run(audio)


def load_audio(path, sr=16000):
    """Audio as mono float32 numpy array at 16 kHz (what Whisper expects), via ffmpeg."""
    import numpy as np
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
                        "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                       capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768.0


def read_playbook():
    try:
        return sheets.read_records(sheets.open_sheet(sheets.get_client(), load_settings()["sheet"]["id"]).worksheet("Playbook"))
    except Exception as e:  # no Playbook: defaults
        print(f"note: Playbook not read ({e}); using defaults")
        return None


def prepare_style(cfg, rows):
    """The clip style winners use (Playbook style.* rows, written by the Researcher)."""
    st, why, _ = clip_style.from_playbook(rows, cfg.get("style_defaults") or {})
    for k, v in (cfg.get("style_force") or {}).items():   # owner's choices beat the winners' data
        if not k.startswith("_"):
            st[k], why[k] = v, "forced in settings.render.style_force (owner)"
    print("Style (from winners):")
    for k in ("captions", "caption_position", "caption_keyword_color", "hook_text", "title_label", "layout"):
        print(f"  {k} = {st.get(k)}  <- {why.get(k, 'default')[:120]}")
    return st


def prepare_edits(cfg, work, rows=None):
    """Effects for this run: Playbook findings > settings.render.edits. Generates the SFX once."""
    ecfg = dict(cfg.get("edits") or {})
    if not ecfg.get("enabled"):
        return None
    if rows is not None:
        flags, src = edits.flags_from_playbook(rows, ecfg)
    else:
        flags, src = {k: bool(ecfg.get(k)) for k in edits.FLAG_KEYS}, {}
    print("Edits:", ", ".join(f"{k}={'on' if v else 'off'} ({src.get(k, 'default')})" for k, v in flags.items()))
    work.mkdir(parents=True, exist_ok=True)
    ecfg["impact_path"], ecfg["whoosh_path"] = work / "sfx_impact.wav", work / "sfx_whoosh.wav"
    ecfg["boom_path"], ecfg["ding_path"] = work / "sfx_boom.wav", work / "sfx_ding.wav"
    for cmd in edits.sfx_cmds(ecfg["impact_path"], ecfg["whoosh_path"]) + edits.meme_sfx_cmds(
            ecfg["boom_path"], ecfg["ding_path"]):
        subprocess.run(cmd, check=True, capture_output=True)
    ecfg["flags"] = flags
    return ecfg


def remove_music(src, work, ecfg):
    """Demucs: keep the voice, turn music + game sound down. Returns the new source or src."""
    wav, out_dir = work / f"{src.stem}.wav", work / "demucs"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", str(wav)],
                   check=True, capture_output=True)
    p = subprocess.run(edits.demucs_cmd(wav, out_dir), capture_output=True, text=True)
    stem = out_dir / "htdemucs" / wav.stem
    if p.returncode != 0 or not (stem / "vocals.wav").exists():
        print(f"  note: music removal failed, original audio kept ({(p.stderr or '').strip()[-100:]})")
        return src
    out = work / f"{src.stem}.nomusic.mp4"
    subprocess.run(edits.remix_cmd(src, stem / "vocals.wav", stem / "no_vocals.wav", out,
                                   ecfg.get("rest_volume", 0.3)), check=True, capture_output=True)
    return out


def save_preview(video, ass_path, chunks, cfg, row, day):
    """Debug copy for checking a clip without opening it: one small frame (in the middle of the
    first caption, else at 3 s) + the subtitle file -> <output_dir>/clips/_debug/<day>/. Never fails the clip."""
    try:
        dbg = Path(cfg["output_dir"]) / CLIPS / "_debug" / day
        dbg.mkdir(parents=True, exist_ok=True)
        t = (chunks[0]["start"] + chunks[0]["end"]) / 2 if chunks else 3.0
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(t, 0.1):.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", "scale=540:-2", str(dbg / f"{row['batch_id']}.jpg")],
                       capture_output=True, timeout=60)
        shutil.copy(str(ass_path), str(dbg / f"{row['batch_id']}.ass.txt"))
        print(f"  {row['batch_id']}: {sum(1 for c in chunks)} caption chunks; preview in {CLIPS}/_debug/{day}/")
    except Exception as e:
        print(f"  note: preview not saved ({e})")


def cut_dead_air(src, work, row, audio, payoff, ecfg, has_audio, words=None):
    """Dead-air cutter pass on the source (before payoff and reframe, so they see the tightened clip).
    v2: cuts the gaps between Whisper `words` (edits.word_gaps); the words are shifted onto the cut
    clip, so Whisper runs once. Returns (new source or src, (cuts, seconds removed) or None, words)."""
    keep = edits.word_gaps(words, edits.loudness(audio), payoff, ecfg)
    if not keep:
        return src, None, words
    tight = work / f"{row['batch_id']}.tight.mp4"
    p = subprocess.run(edits.deadair_cmd(src, tight, keep, has_audio), capture_output=True, text=True)
    if p.returncode != 0 or not tight.exists():
        print(f"  note: dead-air cut failed, clip kept as it was ({p.stderr.strip()[-100:]})")
        return src, None, words
    cuts = len(keep) - 1 + (1 if keep[0][0] > 0 else 0)
    removed = round(len(audio) / edits.SR - sum(b - a for a, b in keep), 1)
    print(f"  {row['batch_id']}: dead air cut: {cuts} gap(s), {removed} s removed")
    row["_deadair_keep"] = keep   # sticker times are moved onto the cut clip the same way as words
    return tight, (cuts, removed), edits.shift_words(words or [], keep)


LOGOS = {"full": "gta6_logo.png", "vi": "gta6_logo_vi.png"}


def logo_file(cfg, row):
    """The Watcher's logo pick for this clip -> Drive assets file (None = no logo: 'none', old rows)."""
    name = LOGOS.get(str(row.get("logo") or "").strip().lower())
    return Path(cfg["output_dir"]) / "assets" / name if name else None


def add_stickers(tmp, row, cfg, tpl, w, h, style, plan, rf, end, work):
    """Skill 'stickers' (OFF until tested): label pills, '?', arrows (Watcher's times + spots), one emoji
    after the hook, the GTA VI logo (Drive assets/gta6_logo.png) -> one overlay pass. Returns tags."""
    st = dict(render.DEFAULT_STYLE, **(style or {}))
    hook_xy, hook_t, size = None, (0.0, 2.5), 96
    if row.get("hook_text") and st.get("hook_text"):
        hk = tpl["hook"]
        text = str(row["hook_text"]).upper()
        fs = render.fit_size(text, hk["size"], 980, 0.5)
        tw = sticker_fx.text_width(text, cfg["fonts_dir"], fs)
        hy = render.hook_pos(tpl, w, h, style)
        size = round(fs * 0.9)
        x = render.W / 2 + tw / 2 + 10
        hook_xy = (x, hy) if x + size < render.W - 20 else (render.W / 2 - size / 2, hy + fs)
        hook_t = (0.0, end if plan and plan.get("loop") else min(hk["seconds"], end))
    _, fg_h, top = render.layout_boxes(w, h, tpl)
    items, tags = sticker_fx.build(
        row, work, cfg["fonts_dir"], tpl["accent"], end, row.get("start_s", 0), tpl.get("layout", "blur"), w, h,
        fg_h, top, (rf or {}).get("path"), row.get("_deadair_keep"), hook_xy, hook_t, size,
        logo_file(cfg, row))
    cmd = sticker_fx.cmd(tmp, work / f"{row['batch_id']}.stk.mp4", items)
    if not cmd:
        return []
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print(f"  note: stickers skipped ({p.stderr.strip()[-120:]})")
        return []
    shutil.move(str(work / f"{row['batch_id']}.stk.mp4"), str(tmp))
    print(f"  {row['batch_id']}: stickers: {', '.join(tags)}")
    return ["stk" + str(len(tags))] if tags else []


def add_flashes(tmp, row, plan, end, has_audio, ecfg, work):
    """Skill 'flashes' (lib/flashes.py): red tint on loud reactions, white flash on the biggest jump cut,
    whip blur on the other jump cuts -> one overlay pass. Returns tags."""
    cuts = flashes.cut_times(row.get("_deadair_keep"))
    fp = flashes.plan(plan.get("hits"), plan.get("payoff"), cuts, end, ecfg)
    cmd = flashes.cmd(tmp, work / f"{row['batch_id']}.fl.mp4", fp, render.W, render.H, end, has_audio, ecfg)
    if not cmd:
        return []
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print(f"  note: flashes skipped ({p.stderr.strip()[-120:]})")
        return []
    shutil.move(str(work / f"{row['batch_id']}.fl.mp4"), str(tmp))
    print(f"  {row['batch_id']}: flashes: red {fp['red']}, white {fp['white']}, whip {fp['whip']}")
    return flashes.tags(fp)


def fetch(row, cfg, js_runtime):
    """Download the clip's segment (once; a file without video is fetched again once).
    -> (src, w, h, dur, has_audio) or a result dict for the Batch row (failed / blocked)."""
    work = Path(cfg["work_dir"])
    work.mkdir(parents=True, exist_ok=True)
    src = work / f"{row['batch_id']}.src.mp4"
    for attempt in (1, 2):   # a cached/partial file without video is deleted and fetched again once
        if not src.exists():
            p = subprocess.run(ytdlp_cmd(row, src, js_runtime), capture_output=True, text=True)
            if p.returncode != 0 or not src.exists():
                msg = ((p.stderr or p.stdout).strip().splitlines() or ["download failed"])[-1]
                if is_bot_block(msg):
                    return {"blocked": True}
                return {"fetch_status": f"failed: {msg[:120]}"}
        try:
            w, h, dur, has_audio = probe(src)
            break
        except (ValueError, subprocess.CalledProcessError) as e:
            src.unlink(missing_ok=True)
            if attempt == 2:
                lf = subprocess.run([sys.executable, "-m", "yt_dlp", "-F", "--no-warnings",
                                     f"https://www.youtube.com/watch?v={row['video_id']}"],
                                    capture_output=True, text=True)
                vids = [l for l in lf.stdout.splitlines() if "video only" in l or " mp4 " in l]
                print(f"  {row['batch_id']}: no video in download; formats listed with video: {len(vids)}")
                print("   " + ((lf.stderr or lf.stdout).strip().splitlines() or ["(no output)"])[-1][:200])
                return {"fetch_status": f"failed: bad download ({e})"[:140]}
    return src, w, h, dur, has_audio


class Editor:
    """Gemini for the ref8 graphics plan (Colab secret GEMINI_API_KEY; usage counted in Drive). None = no plans."""

    def __init__(self, cfg):
        self.cfg, self._gem = cfg, None

    def get(self):
        if self._gem is False:
            return None
        if self._gem is None:
            try:
                from lib.gemini import Gemini, Usage
                g = (self.cfg.get("ref8") or {}).get("gemini", {})
                usage = Path(self.cfg["output_dir"]) / "_editor_usage.json"
                self._gem = Gemini(g.get("models", ["gemini-flash-lite-latest"]), g.get("daily_budget", 40), "editor",
                                   usage=Usage(usage), requests_per_minute=g.get("requests_per_minute", 10))
            except Exception as e:
                self._gem = False
                print(f"note: no Gemini editor plans this run, graphics skipped ({str(e)[:120]})")
                return None
        return self._gem


def ref8_measure(path):
    """Cuts per minute of a finished clip (lib/styles cut finder on small grey frames)."""
    from lib import styles
    try:
        frames, fps = reframe.read_gray(path, 15, 96)
        diffs = styles.frame_diffs(frames)
        cuts = styles.cuts_from_diffs(diffs, fps)
        dur = len(frames) / fps if fps else 0
        return len(cuts) / dur * 60 if dur else None
    except Exception as e:
        print(f"  note: checker could not measure ({str(e)[:80]})")
        return None


def render_ref8(row, cfg, transcriber, day, js_runtime, editor=None):
    """8 Dec reference style (lib/newstyle.py): every old skill off; split 50/50 or full screen, framing cuts,
    one-word seam captions with colour words, FCK swears, Gemini graphics, flashes, checker loop."""
    got = fetch(row, cfg, js_runtime)
    if isinstance(got, dict):
        return got
    src, w, h, dur, has_audio = got
    rc = cfg.get("ref8") or {}
    work = Path(cfg["work_dir"])
    bid, brand = row["batch_id"], row["brand"]
    words, lang = transcriber.words(src) if has_audio else ([], "")
    if words and lang == "hi" and cfg.get("caption_script", "roman") == "roman":
        words = [{**x, "word": hinglish.text(x["word"])} for x in words]
    words = newstyle.mask_swears(words, load_rules().get("captions", {}).get("mask_words", []))
    end = newstyle.clean_end(words, dur, rc.get("min_seconds", 8.0)) if rc.get("clean_end", True) else None
    if end:   # round 1: end right after a finished sentence / pause, not mid-word on the Watcher's padding
        print(f"  {bid}: ends clean: {dur:.1f} -> {end} s")
        dur = end
        words = [dict(x, end=min(x["end"], dur)) for x in words if x["start"] < dur - 0.05]
    tpl = render.load_template(brand)
    facecam, path, cam_absent = None, None, []
    rcfg = dict(cfg.get("reframe") or {}, face_samples=rc.get("face_samples", 16),
                face_min_share=rc.get("face_min_share", 0.35))
    if w > h:
        try:
            rf = reframe.analyze(src, dur, rcfg)
            facecam, path = rf.get("facecam"), rf.get("path") or None
            cam_absent = rf.get("cam_absent") or []
        except Exception as e:
            print(f"  note: reframe failed, centre crop ({str(e)[:80]})")
    split = bool(facecam)
    if split and cam_absent:
        print(f"  {bid}: facecam off screen at {cam_absent} -> full-screen gameplay there")
    plan = newstyle.ask_editor(editor.get() if editor else None, row, dur, brand)
    hits = list(plan.get("reactions") or [])
    if not hits and has_audio:
        try:
            _, hits = edits.analyze(load_audio(src))
        except Exception as e:
            print(f"  note: loudness hits skipped ({str(e)[:80]})")
    if rc.get("graphics", "full") == "full":
        plan = newstyle.ensure_graphics(plan, dur, hits, brand)
    if plan:
        print(f"  {bid}: editor plan: " + ", ".join(f"{k} {len(v)}" for k, v in plan.items() if isinstance(v, list) and v))
    crop_top = plan.get("source_captions_top") or 0
    if crop_top:
        print(f"  {bid}: source has its own captions from y={crop_top:.2f} -> cropped away")
    quiet = newstyle.quiet_spans(words, dur, rc.get("quiet_s", 1.2)) if split else []
    if split and cam_absent:
        quiet = sorted(quiet + [(a, min(b, dur)) for a, b in cam_absent if a < dur])
    avoid = [(c["at"] - 0.2, c["at"] + c["dur"] + 0.2) for c in plan.get("circle", []) + plan.get("arrow", [])]
    ass = work / f"{bid}.ass"
    ass.write_text(newstyle.build_ass(words, plan.get("labels"), row.get("hook_text", ""), row.get("creator_credit", ""),
                                      dur, brand, tpl["accent"], split, H_SEAM, rc,
                                      fonts_dir=cfg["fonts_dir"]), encoding="utf-8")
    src_rate = ref8_measure(src) or 0
    every, tags = newstyle.cut_interval(src_rate, rc), []
    print(f"  {bid}: source cuts {src_rate:.0f}/min -> framing cut every {every} s")
    tmp = work / f"{bid}.out.mp4"
    ecfg = cfg.get("edits") or {}
    fp = {"red": [], "white": [], "whip": []}
    for rnd in range(1, rc.get("checker_rounds", 3) + 1):
        cuts = newstyle.framing_cuts(words, dur, every)
        zooms = newstyle.zoom_spans(cuts, dur, avoid)
        fp = flashes.plan(hits, None, cuts, dur, ecfg)
        whip = dict(whips=fp["whip"], whip_s=ecfg.get("whip_seconds", 0.15), whip_px=ecfg.get("whip_px", 36))
        p = subprocess.run(newstyle.main_cmd(src, ass, cfg["fonts_dir"], tmp, w, h, dur, has_audio, facecam, path, zooms,
                                             quiet, rc.get("zoom_in", 1.12), crop_top=crop_top, **whip),
                           capture_output=True, text=True)
        if p.returncode != 0 and (path or zooms or quiet or crop_top):   # never lose a clip: plain retry
            print(f"  note: ref8 main pass failed, retrying plain ({p.stderr.strip()[-160:]})")
            cuts, zooms, quiet, path, crop_top = [], [], [], None, 0
            fp = {"red": fp["red"], "white": [], "whip": []}
            p = subprocess.run(newstyle.main_cmd(src, ass, cfg["fonts_dir"], tmp, w, h, dur, has_audio, facecam),
                               capture_output=True, text=True)
        if p.returncode != 0:
            err = p.stderr.strip()
            return {"fetch_status": "done", "render_status": f"failed: {err[:80]} ... {err[-100:]}"}
        if rnd == rc.get("checker_rounds", 3) or not cuts:
            break
        measured = ref8_measure(tmp)
        new, why = newstyle.check(measured, every, rc)
        print(f"  {bid}: checker round {rnd}: {why}" + (f" -> cut every {new} s" if new else " (ok)"))
        if not new:
            break
        every = new
    tags += ["ref8", "split" if split else "full", f"cuts{len(cuts)}"] + (["quiet"] if quiet else []) + \
        (["end"] if end else []) + (["capcrop"] if crop_top else []) + (["camgaps"] if split and cam_absent else [])
    try:
        items, gtags = newstyle.graphics(plan, row, work, cfg["fonts_dir"], tpl["accent"], brand, src, w, h, split,
                                         path, quiet, dur, crop_top=crop_top)
        cmd = sticker_fx.cmd(tmp, work / f"{bid}.gfx.mp4", items)
        if cmd:
            pg = subprocess.run(cmd, capture_output=True, text=True)
            if pg.returncode == 0:
                shutil.move(str(work / f"{bid}.gfx.mp4"), str(tmp))
                tags += gtags
            else:
                print(f"  note: graphics skipped ({pg.stderr.strip()[-120:]})")
    except Exception as e:
        print(f"  note: graphics skipped ({str(e)[:120]})")
    if fp["whip"]:
        tags.append(f"whip{len(fp['whip'])}")          # blurred in the main pass, under the text
    try:
        fl = dict(fp, whip=[])                           # red / white flashes over the finished picture
        fc = flashes.cmd(tmp, work / f"{bid}.fl.mp4", fl, render.W, render.H, dur, has_audio, ecfg)
        if fc:
            pf = subprocess.run(fc, capture_output=True, text=True)
            if pf.returncode == 0:
                shutil.move(str(work / f"{bid}.fl.mp4"), str(tmp))
                tags += flashes.tags(fl)
            else:
                print(f"  note: flashes skipped ({pf.stderr.strip()[-120:]})")
    except Exception as e:
        print(f"  note: flashes skipped ({str(e)[:120]})")
    mp4, txt = output_paths(cfg["output_dir"], row, day)
    mp4.parent.mkdir(parents=True, exist_ok=True)
    save_preview(tmp, ass, [{"start": x["start"], "end": x["end"]} for x in words[:1]], cfg, row, day)
    shutil.move(str(tmp), str(mp4))
    txt.write_text(render.post_text(row, music_pick(SOUNDS, bid)), encoding="utf-8")
    print(f"  {bid} {brand}: {dur:.0f}s, {len(words)} words ({lang}), [{','.join(tags)}] -> {mp4}")
    return {"fetch_status": "done", "render_status": "done", "output_path": str(mp4),
            "rendered_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "template_version": "ref8+" + ",".join(tags)}


H_SEAM = render.H // 2


def render_one(row, cfg, transcriber, day, js_runtime, ecfg=None, style=None, test=None):
    """test = {"force": {skill: on/off}, "out": Path} -> render to that file only (skill test run:
    nothing else is written)."""
    got = fetch(row, cfg, js_runtime)
    if isinstance(got, dict):
        return got
    src, w, h, dur, has_audio = got
    work = Path(cfg["work_dir"])
    plan, used, words, lang, flags = None, src, None, "", {}
    if ecfg and has_audio and ecfg.get("remove_music"):
        used = remove_music(src, work, ecfg)
    if ecfg and has_audio:
        flags = edits.experiment_flags(ecfg["flags"], row["batch_id"], ecfg.get("experiments"))
        flags.update(ecfg.get("force") or {})          # USE_SKILLS: on for this whole run
        flags.update((test or {}).get("force") or {})
        audio = load_audio(used)
        payoff, hits = edits.analyze(audio)
        cut = None
        if flags.get("deadair"):
            words, lang = transcriber.words(used)
            used, cut, words = cut_dead_air(used, work, row, audio, payoff, ecfg, has_audio, words)
            if cut:
                w, h, dur, has_audio = probe(used)
                payoff, hits = edits.analyze(load_audio(used))
        plan = edits.plan(dur, payoff, hits, flags, ecfg)
        plan["source_end"], plan["deadair"] = dur, cut
        if flags.get("memesfx"):
            kind = edits.payoff_sound(row)
            edits.apply_payoff_sound(plan, kind, ecfg)
            if plan.get("payoff_sfx"):
                print(f"  {row['batch_id']}: payoff sound: {plan['payoff_sfx']} at {plan['payoff']} s")
            n = len(plan["impacts"]) + len(plan["whooshes"])
            edits.limit_sfx(plan, ecfg)
            if len(plan["impacts"]) + len(plan["whooshes"]) < n:
                print(f"  {row['batch_id']}: sound effects {n} -> {len(plan['impacts']) + len(plan['whooshes'])}")
    if words is None:
        words, lang = transcriber.words(used) if has_audio else ([], "")
    if plan and flags.get("deadair") and words:
        min_end = max(edits.loop_min_end(plan["end"], ecfg), (plan.get("payoff") or 0) + 0.5,
                      plan["end"] - ecfg.get("end_max_trim", 1.0))   # 4 Dec: never more than ~1 s off the end
        new_end = edits.sentence_end(words, plan["end"], min_end)
        if new_end < plan["end"]:
            print(f"  {row['batch_id']}: ends on a finished sentence: {plan['end']} -> {new_end} s")
            plan["end"], plan["sentence_end"] = new_end, True
            plan["impacts"] = [t for t in plan["impacts"] if t < new_end - 0.3]
            plan["whooshes"] = [t for t in plan["whooshes"] if t < new_end - 0.3]
            plan["zooms"] = [z for z in plan["zooms"] if z < new_end - 0.5]
    if words and lang == "hi" and cfg.get("caption_script", "roman") == "roman":   # 29 Nov: Hinglish captions
        words = [{**w, "word": hinglish.text(w["word"])} for w in words]
    words = render.mask_words(words, load_rules().get("captions", {}).get("mask_words", []))
    tpl = render.load_template(row["brand"])
    if flags.get("oneword"):   # one big word at a time (reference study: 4 of 6 viral stream clips)
        tpl["caption"] = {**tpl["caption"], "max_words": 1,
                          "size": round(tpl["caption"]["size"] * (ecfg or {}).get("oneword_scale", 1.25))}
        rf_one = True
    else:
        rf_one = False
    if style and style.get("layout"):
        tpl["layout"] = style["layout"]
    rf, rf_tags = None, []
    rcfg = cfg.get("reframe") or {}
    if rcfg.get("enabled") and w > h:
        rf = reframe.analyze(used, dur, rcfg)
        if rf["facecam"] and edits.experiment_flags({}, row["batch_id"], {"split": rcfg.get("split_share", 0.5)})["split"]:
            tpl["layout"] = "split"
            tpl["split_band"] = rcfg.get("split_band")
            tpl["split_cam_h"] = render.split_cam_h(rf["facecam"], w, h, band=rcfg.get("split_band"))
            rf_tags.append("split")
        if flags.get("centrelock") and tpl.get("layout") == "fill" and rf["path"]:
            share = reframe.centre_share(rf["path"], w, h)
            if share >= (ecfg or {}).get("centrelock_share", 0.9):
                print(f"  {row['batch_id']}: centre-lock (action in the centre {share:.0%} of the time)")
                rf["path"] = []
                rf_tags.append("centrelock")
        if tpl.get("layout") in ("fill", "split") and rf["path"]:
            rf_tags.append("follow")
        print(f"  {row['batch_id']}: facecam={'yes' if rf['facecam'] else 'no'}, layout={tpl.get('layout')}")
    chunks = render.chunk_words(words, tpl["caption"]["max_words"], tpl["caption"]["pause_split"])
    ass_path = work / f"{row['batch_id']}.ass"
    ass_path.write_text(render.build_ass(tpl, chunks, row.get("title_label", ""), row.get("hook_text", ""),
                                         row.get("creator_credit", ""), dur, w, h, style,
                                         hook_full=bool(plan and plan.get("loop"))), encoding="utf-8")
    mp4, txt = output_paths(cfg["output_dir"], row, day)
    mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = work / f"{row['batch_id']}.out.mp4"
    end = plan["end"] if plan else dur
    zoom = (plan["zooms"], ecfg.get("zoom_amount", 0.12)) if plan and plan["zooms"] else None
    p = subprocess.run(render.ffmpeg_cmd(used, ass_path, cfg["fonts_dir"], tmp, tpl, w, h, end, has_audio, zoom,
                                         rf), capture_output=True, text=True)
    if p.returncode != 0 and (zoom or rf):   # never lose a clip over a zoom or reframe: retry plain
        print(f"  note: zoom/reframe failed, retrying plain ({p.stderr.strip()[:200]})")
        if plan:
            plan["zooms"] = []
        if tpl.get("layout") == "split":
            tpl["layout"] = (style or {}).get("layout", "fill")
            ass_path.write_text(render.build_ass(tpl, chunks, row.get("title_label", ""), row.get("hook_text", ""),
                                                 row.get("creator_credit", ""), dur, w, h, style,
                                                 hook_full=bool(plan and plan.get("loop"))), encoding="utf-8")
        rf_tags = []
        p = subprocess.run(render.ffmpeg_cmd(used, ass_path, cfg["fonts_dir"], tmp, tpl, w, h, end, has_audio),
                           capture_output=True, text=True)
    if p.returncode != 0:
        err = p.stderr.strip()
        return {"fetch_status": "done", "render_status": f"failed: {err[:80]} ... {err[-100:]}"}
    edit_tags = []
    if flags.get("bleep") and has_audio:
        spans = [(a, b) for a, b in edits.bleep_spans(words) if a < end]
        if spans:
            bl = work / f"{row['batch_id']}.bleep.mp4"
            pb = subprocess.run(edits.bleep_cmd(tmp, bl, spans, (ecfg or {}).get("bleep_freq", 1000),
                                                (ecfg or {}).get("bleep_volume", 0.8)), capture_output=True, text=True)
            if pb.returncode == 0:
                shutil.move(str(bl), str(tmp))
                edit_tags.append(f"bleep{len(spans)}")
                print(f"  {row['batch_id']}: bleeped {len(spans)} word(s)")
            else:
                print(f"  note: bleep skipped ({pb.stderr.strip()[-100:]})")
    if rf_one:
        edit_tags.append("oneword")
    if flags.get("stickers"):
        try:
            edit_tags += add_stickers(tmp, row, cfg, tpl, w, h, style, plan, rf, end, work)
        except Exception as e:   # never lose a clip over a sticker
            print(f"  note: stickers skipped ({str(e)[:120]})")
    if flags.get("flashes") and plan:
        try:
            edit_tags += add_flashes(tmp, row, plan, end, has_audio, ecfg, work)
        except Exception as e:   # never lose a clip over a flash
            print(f"  note: flashes skipped ({str(e)[:120]})")
    if plan:
        plan["freeze_box"] = render.freeze_box(tpl, w, h, style, bool(row.get("hook_text")))
        impact = ecfg.get(f"{plan['payoff_sfx']}_path") if plan.get("payoff_sfx") else None
        cmd = edits.pass2_cmd(tmp, work / f"{row['batch_id']}.fx.mp4", plan, impact or ecfg["impact_path"],
                              ecfg["whoosh_path"], ecfg)
        if cmd:
            p2 = subprocess.run(cmd, capture_output=True, text=True)
            if p2.returncode == 0:
                shutil.move(str(work / f"{row['batch_id']}.fx.mp4"), str(tmp))
            else:
                print(f"  note: effects pass failed, plain clip kept ({p2.stderr.strip()[-100:]})")
                plan["replay"], plan["impacts"], plan["whooshes"] = None, [], []
        if plan.get("loop"):
            looped = work / f"{row['batch_id']}.loop.mp4"
            _, _, tdur, t_audio = probe(tmp)
            frames, lfps = reframe.read_gray(tmp, ecfg.get("loop_fps", 10), 48)
            lo, hi = edits.loop_window(plan, tdur, ecfg.get("loop_tail", 2.0), edits.loop_min_end(tdur, ecfg),
                                       ecfg.get("end_max_trim", 1.0))
            pts = edits.loop_points(frames, lfps, lo, hi, ecfg.get("loop_max_start", 0.5))
            p3 = (subprocess.run(edits.loop_cmd(tmp, looped, pts[0], pts[1], t_audio), capture_output=True, text=True)
                  if pts else None)
            if p3 is not None and p3.returncode == 0:
                shutil.move(str(looped), str(tmp))
                print(f"  loop: {pts[0]}-{pts[1]} s, jump {pts[2]} (0 = identical frames)")
            else:
                print(f"  note: loop ending skipped ({(p3.stderr.strip()[-100:] if p3 else 'clip too short')})")
                plan["loop"] = False
        edit_tags += edits.tags(plan, bool(ecfg.get("remove_music")) and used != src)
        if plan.get("sentence_end"):
            edit_tags.append("sentend")
    edit_tags += rf_tags
    if test:   # skill test: one file to compare, nothing else written
        test["out"].parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), str(test["out"]))
        print(f"  {row['batch_id']}: test render [{','.join(edit_tags) or 'plain'}] -> {test['out']}")
        return {"render_status": "done", "output_path": str(test["out"]), "tags": edit_tags}
    save_preview(tmp, ass_path, chunks, cfg, row, day)
    shutil.move(str(tmp), str(mp4))  # Drive is a different disk: move, not rename
    txt.write_text(render.post_text(row, music_pick(SOUNDS, row.get("batch_id"))), encoding="utf-8")
    print(f"  {row['batch_id']} {row['brand']}: {dur:.0f}s, {len(words)} words ({lang}) -> {mp4}")
    return {"fetch_status": "done", "render_status": "done", "output_path": str(mp4),
            "rendered_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "template_version": str(tpl.get("version", "")) + ("+" + ",".join(edit_tags) if edit_tags else "")
                                + (f"|{clip_style.tag(style)}" if style else "")}


SKILL_TESTS = "_skill_tests"
TESTABLE = ("deadair", "memesfx", "shake", "freeze", "loop", "zoom", "impact", "whoosh", "replay",
            "end_after_payoff", "bleep", "centrelock", "oneword", "stickers", "flashes")


def test_rows(rows, limit):
    """Skill test: the newest approved clips, rendered already or not (newest batch first)."""
    out = [r for r in rows if str(r.get("approved", "")).strip().lower() in YES and r.get("batch_id")]
    out.sort(key=_batch_day, reverse=True)
    return out[:limit]


def run_skill_test(skills, rows, cfg, transcriber, js_runtime, ecfg, style, limit):
    """The owner tests a new skill on REAL clips before it is switched on: every clip twice, without
    and with the skills -> <output_dir>/_skill_tests/<day>/<batch_id>__base.mp4 and __<skills>.mp4.
    The Batch tab is not touched and nothing gets posted. Returns the number of clips done."""
    day = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    folder, tag, done = Path(cfg["output_dir"]) / SKILL_TESTS / day, "+".join(skills), 0
    for row in test_rows(rows, limit):
        for name, on in (("base", False), (tag, True)):
            test = {"force": {s: on for s in skills}, "out": folder / f"{row['batch_id']}__{name}.mp4"}
            try:
                res = render_one(row, cfg, transcriber, day, js_runtime, ecfg, style, test)
            except Exception as e:  # keep going with the other clips
                res = {"render_status": f"failed: {type(e).__name__}: {str(e)[:100]}"}
            if res.get("blocked"):
                print("STOPPED: YouTube's bot check. Runtime > Disconnect and delete runtime, then run again.")
                return done
            if res.get("render_status") != "done":
                print(f"  {row['batch_id']} {name}: {res}")
        done += 1
    print(f"Skill test done: {done} clip(s), each as __base.mp4 and __{tag}.mp4 -> {folder}")
    return done


def cleanup_posted(output_dir, posted_rows, keep=(), unposted_days=None, today=None):
    """29 Nov (owner): once a clip is posted, delete its files from Drive: the video, its .txt post
    text and its _debug preview + caption file. Posted = it has a row in the Posted tab (YouTube rows
    are found automatically by log_posts discover). Runs in Colab, which is signed in as the owner, so
    the files go to Drive's trash (kept 30 days there). `keep`: batch_ids being re-rendered now.
    unposted_days: clips never posted are deleted too once their batch date is that many days old
    (owner, 29 Nov: 7). -> number of files deleted. Never raises."""
    posted = {str(r.get("batch_id", "")).strip() for r in posted_rows} - {""}
    keep = set(keep)
    root, n = Path(output_dir), 0
    if not root.exists():
        return 0
    today = today or datetime.now(timezone.utc).date()

    def old(bid):
        try:
            return unposted_days is not None and (today - datetime.strptime(bid[:10], "%Y-%m-%d").date()).days > unposted_days
        except ValueError:
            return False
    files = [*root.glob("*/*/*"), *root.glob("_debug/*/*"),                 # before 4 Dec
             *root.glob(f"{CLIPS}/*/*/*"), *root.glob(f"{CLIPS}/_debug/*/*")]   # from 4 Dec
    for f in files:
        bid = f.name.split(".")[0]
        if bid not in keep and (bid in posted or old(bid)) and f.is_file() and f.suffix in (".mp4", ".txt", ".jpg"):
            try:
                f.unlink()
                n += 1
            except OSError as e:
                print(f"  note: could not delete {f.name} ({e})")
    return n


def main():
    settings = load_settings()
    cfg = dict(settings["render"])
    for key, env in (("output_dir", "CLIPPER_OUTPUT_DIR"), ("work_dir", "CLIPPER_WORK_DIR"),
                     ("fonts_dir", "CLIPPER_FONTS_DIR")):
        cfg[key] = os.environ.get(env, cfg[key])
    js_runtime = os.environ.get("YTDLP_JS_RUNTIME")
    try:
        ss = sheets.open_sheet(sheets.get_client(), settings["sheet"]["id"])
        sheets.ensure_tab(ss, TAB, TABS[TAB])
        ws = ss.worksheet(TAB)
        rows = sheets.read_records(ws)
    except sheets.SheetSetupError as e:
        print(f"RENDER FAILED (sheet): {e}")
        return 1
    skills = [s.strip() for s in os.environ.get("CLIPPER_TEST_SKILLS", "").split(",") if s.strip()]
    if skills:
        unknown = [s for s in skills if s not in TESTABLE]
        skills = [s for s in skills if s in TESTABLE]
        if unknown:
            print(f"note: unknown skill(s) ignored: {', '.join(unknown)} (known: {', '.join(TESTABLE)})")
        if not skills:
            return 1
        limit = int(os.environ.get("CLIPPER_MAX_CLIPS") or 0) or 3
        print(f"SKILL TEST: {', '.join(skills)} on the {limit} newest approved clips "
              "(Batch tab untouched, nothing posted).")
        transcriber, playbook = Transcriber(cfg["whisper_model"]), read_playbook()
        style = prepare_style(cfg, playbook)
        ecfg = prepare_edits(cfg, Path(cfg["work_dir"]), playbook)
        if not ecfg:
            print("Edits are switched off in settings (render.edits.enabled): nothing to test.")
            return 1
        return 0 if run_skill_test(skills, rows, cfg, transcriber, js_runtime, ecfg, style, limit) else 1
    limit = int(os.environ.get("CLIPPER_MAX_CLIPS") or 0) or cfg["max_clips_per_run"]
    max_age = cfg.get("max_batch_age_days", 1)
    again = [s.strip() for s in os.environ.get("CLIPPER_RERENDER", "").split(",") if s.strip()]
    if cfg.get("delete_after_post", True):
        try:
            n = cleanup_posted(cfg["output_dir"], sheets.read_records(ss.worksheet("Posted")), keep=again,
                               unposted_days=cfg.get("delete_unposted_after_days", 7))
            if n:
                print(f"Deleted {n} file(s) of clips already posted or never posted after "
                      f"{cfg.get('delete_unposted_after_days', 7)} days (Drive trash keeps them 30 days).")
        except Exception as e:   # never block the render on this
            print(f"note: clean-up of posted clips skipped ({str(e)[:100]})")
    try:
        SOUNDS[:] = sheets.read_records(ss.worksheet("Sounds"))
    except Exception:
        SOUNDS[:] = []   # no Sounds tab yet (Style Learner not run): no music idea in the .txt
    todo = to_render(rows, limit, max_age, rerender=again)
    for day_rows in {str(r.get("batch_id", ""))[:10]: None for r in todo}:   # same emoji on max 2 clips per batch
        n = sticker_fx.vary_emoji([r for r in todo if str(r.get("batch_id", "")).startswith(day_rows)])
        if n:
            print(f"Hook emoji: {n} repeat(s) swapped in batch {day_rows} (max 2 of the same).")
    if again:
        missing = sorted(set(again) - {r.get("batch_id") for r in todo})
        print(f"Re-rendering {len(todo)} clip(s): {', '.join(r['batch_id'] for r in todo)}"
              + (f" (not found in the Batch tab: {', '.join(missing)})" if missing else ""))
    else:
        print(f"{len(todo)} approved clips to render (newest first; batches older than {max_age} day(s) skipped).")
    if not todo:
        print("Nothing to do. Type 'yes' in the approved column of the Batch tab first.")
        return 0
    transcriber = Transcriber(cfg["whisper_model"])
    playbook = read_playbook()
    style = prepare_style(cfg, playbook)
    ecfg = prepare_edits(cfg, Path(cfg["work_dir"]), playbook)
    use = [s.strip() for s in os.environ.get("CLIPPER_USE_SKILLS", "").split(",") if s.strip()]
    if use and ecfg:   # owner's choice for THIS render only: real clips, saved and posted as usual
        ecfg["force"] = {s: True for s in use if s in TESTABLE}
        print(f"Skills switched on for this render only: {', '.join(ecfg['force']) or 'none (unknown names)'}")
    day = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    headers = TABS[TAB]
    ok = 0
    ref8 = (cfg.get("style_mode") == "ref8") and not use
    editor = Editor(cfg) if ref8 else None
    if ref8:
        print("Style: ref8 (8 Dec reference teardown): old editing skills OFF, Gemini graphics + flashes + checker.")
    for row in todo:
        try:
            result = (render_ref8(row, cfg, transcriber, day, js_runtime, editor) if ref8 else
                      render_one(row, cfg, transcriber, day, js_runtime, ecfg, style))
        except Exception as e:  # keep going with the other clips
            result = {"render_status": f"failed: {type(e).__name__}: {str(e)[:100]}"}
            if (Path(cfg["work_dir"]) / f"{row['batch_id']}.src.mp4").exists():
                result["fetch_status"] = "done"
        if result.get("blocked"):   # YouTube's bot check: nothing is marked failed, retried next run
            print("STOPPED: YouTube asks Colab to 'sign in to confirm you're not a bot'.\n"
                  "  Fix: Runtime > Disconnect and delete runtime, then Run all (new IP).\n"
                  "  If it keeps happening: put cookies.txt in Drive/GTA6 Clipper (see CLAUDE.md).")
            break
        sheets.set_values(ws, headers, "batch_id", {row["batch_id"]: result})
        if result.get("render_status") == "done":
            ok += 1
        else:
            print(f"  {row['batch_id']}: {result}")
    print(f"Rendered {ok}/{len(todo)}. Clips are in Google Drive -> {Path(cfg['output_dir']) / CLIPS}")
    return 0 if ok == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
