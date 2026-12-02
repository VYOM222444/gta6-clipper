"""Style Learner, piece 1: measure how a Short is edited, the way Claude does it in chat.

For one video file it makes frame grids (images to look at) and measures:
  - cuts        frame jumps far above the motion around them -> times, cuts per 10 s, first cut
                (also counts glitch / colour flashes; checked on a real stream Short: all 13
                hand-checked cuts found)
  - camera      per-frame motion between small grey frames:
                  freeze = frames that don't change, shake = the picture jumping back and forth,
                  zoom   = left and right halves moving apart (in) or together (out)
  - sound       loudness curve -> sudden loud hits (sound effects, impacts, shouts, a word after a
                pause: piece 5 separates sound effects from speech with Whisper's word times),
                how much of the Short is loud
Pure helpers (cuts_from_diffs, freeze_spans, shake_spans, zoom_spans, sound_hits, pick_new) are
tested without ffmpeg; measure() / grids() need ffmpeg (Colab).

Owner (1 Dec): study the top Shorts found by the Researcher + Scout every batch, only new ones,
group by format, more views = more weight; download -> study -> delete the video, keep the grids.
"""
import json
import re
import subprocess
from pathlib import Path

import numpy as np

SR = 16000
FRAME = 0.05            # loudness window, s
GRID_FPS = 2            # overview grid
FAST_FPS = 10           # hook / payoff grids
MOTION_FPS = 30         # freeze / shake need the full frame rate


# --- which Shorts to study -----------------------------------------------------------------------

def _views(r):
    try:
        return int(float(str(r.get("views") or 0).replace(",", "")))
    except ValueError:
        return 0


STUDY_FORMATS = ("stream_clip", "gameplay_clip", "comparison", "edit_montage", "news_talk")


def fmt_of(r):
    """The Researcher's format tag; Shorts tagged before `format` existed: a facecam = stream_clip."""
    try:
        f = json.loads(r.get("features") or "{}") or {}
    except (ValueError, TypeError, AttributeError):
        return ""
    if not isinstance(f, dict):
        return ""
    if f.get("format"):
        return f["format"]
    if f.get("facecam") is True or f.get("layout") == "split_screen_facecam":
        return "stream_clip"
    return ""


def pick_new(research_rows, studied_ids, top_n=100, per_run=30, formats=STUDY_FORMATS):
    """The top `top_n` Shorts by views (one per video) of the formats we make, minus the ones already
    studied, biggest first, at most `per_run`. 2 Dec: the top 5 by views included 2 real-life family
    skits titled "GTA 6", so skits / other / not-yet-tagged Shorts are skipped."""
    best = {}
    for r in research_rows:
        vid, url = str(r.get("video_id") or ""), r.get("url")
        if formats and fmt_of(r) not in formats:
            continue
        if vid and url and _views(r) > _views(best.get(vid, {})):
            best[vid] = r
    top = sorted(best.values(), key=_views, reverse=True)[:top_n]
    return [r for r in top if str(r["video_id"]) not in studied_ids][:per_run]


# --- pure measurements -----------------------------------------------------------------------------

def merge_close(times, gap=0.25):
    out = []
    for t in sorted(times):
        if not out or t - out[-1] >= gap:
            out.append(t)
    return out


def _runs(mask, fps, min_s):
    """[(start_s, end_s)] of True runs at least min_s long."""
    out, start = [], None
    for i, v in enumerate(list(mask) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if (i - start) / fps >= min_s:
                out.append((round(start / fps, 2), round(i / fps, 2)))
            start = None
    return out


def frame_diffs(frames):
    if len(frames) < 2:
        return np.zeros(0)
    return np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))


def cuts_from_diffs(diffs, fps, min_jump=15.0, ratio=3.0, window_s=0.5, gap=0.25):
    """Hard cuts = a frame jump far above the motion around it (no extra ffmpeg pass).
    Checked on a real stream Short against hand-checked cut times."""
    n, w = len(diffs), max(2, int(window_s * fps))
    out = []
    for i in range(n):
        d = diffs[i]
        if d < min_jump or (i > 0 and diffs[i - 1] > d) or (i + 1 < n and diffs[i + 1] > d):
            continue
        around = np.r_[diffs[max(0, i - w):max(0, i - 1)], diffs[i + 2:i + 2 + w]]
        before, after = diffs[max(0, i - 3):i], diffs[i + 1:i + 4]
        if len(before) and d < 1.5 * float(np.median(before)):
            continue
        if len(after) and d < 1.5 * float(np.median(after)):
            continue          # the start of fast motion, not a cut
        if len(around) == 0 or d >= ratio * max(float(np.median(around)), 1.0):
            out.append(round((i + 1) / fps, 2))
    return merge_close(out, gap)


def freeze_spans(diffs, fps, cuts=(), still=0.6, min_s=0.4):
    """Spans where the picture doesn't change (a freeze frame / held still)."""
    return _runs(diffs < still, fps, min_s)


def shift(a, b):
    """(dx, dy) in pixels that best moves frame a onto frame b (phase correlation)."""
    fa, fb = np.fft.fft2(a - a.mean()), np.fft.fft2(b - b.mean())
    r = fa * np.conj(fb)
    r /= np.abs(r) + 1e-9
    c = np.abs(np.fft.ifft2(r))
    y, x = np.unravel_index(int(np.argmax(c)), c.shape)
    h, w = a.shape
    if y > h // 2:
        y -= h
    if x > w // 2:
        x -= w
    return -x, -y


def shifts(frames):
    return [shift(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]


def shake_spans(moves, fps, min_px=1, min_flips=3, window_s=0.4):
    """Spans where the picture jumps back and forth: >= min_flips direction flips within window_s.
    Needs frames at the video's own rate (~30 fps): at 10 fps a fast shake is invisible."""
    flips = []          # frame index of every direction flip
    last, last_i = None, -99
    for i, (dx, dy) in enumerate(moves):
        d = dx if abs(dx) >= abs(dy) else dy
        if abs(d) < min_px:
            continue
        sgn = 1 if d > 0 else -1
        if last is not None and sgn != last and i - last_i <= 3:
            flips.append(i)
        last, last_i = sgn, i
    win = window_s * fps
    out = []
    for k in range(len(flips) - min_flips + 1):
        a, b = flips[k], flips[k + min_flips - 1]
        if b - a <= win:
            a_s, b_s = round(a / fps, 2), round((b + 1) / fps, 2)
            if out and a_s <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], b_s))
            else:
                out.append((a_s, b_s))
    return out


def zoom_by(a, s):
    """Frame a seen through a centre zoom of s (> 1 = zoomed in), same size (bilinear)."""
    h, w = a.shape
    ys = (np.arange(h) - (h - 1) / 2) / s + (h - 1) / 2
    xs = (np.arange(w) - (w - 1) / 2) / s + (w - 1) / 2
    y0 = np.clip(np.floor(ys).astype(int), 0, h - 2)
    x0 = np.clip(np.floor(xs).astype(int), 0, w - 2)
    fy, fx = (ys - y0)[:, None], (xs - x0)[None, :]
    tl, tr = a[y0][:, x0], a[y0][:, x0 + 1]
    bl, br = a[y0 + 1][:, x0], a[y0 + 1][:, x0 + 1]
    return (tl * (1 - fx) + tr * fx) * (1 - fy) + (bl * (1 - fx) + br * fx) * fy


ZOOM_STEPS = (1.015, 1.03, 1.06, 1.1, 1.15)


def zoom_step(a, b, gain=0.8):
    """+1 if b looks like a zoomed in, -1 zoomed out, 0 neither (centre 80% compared)."""
    h, w = a.shape
    m = (slice(h // 10, h - h // 10), slice(w // 10, w - w // 10))
    base = np.abs(a - b)[m].mean()
    if base < 1.0:
        return 0
    zin = min(np.abs(zoom_by(a, s) - b)[m].mean() for s in ZOOM_STEPS)
    zout = min(np.abs(zoom_by(b, s) - a)[m].mean() for s in ZOOM_STEPS)
    best = min(zin, zout)
    if best > gain * base:
        return 0
    return 1 if zin < zout else -1


def zoom_spans(frames, fps, step=2, min_s=0.3, cuts=()):
    """Steady zoom in / out between frames `step` apart (cuts ignored). -> [(start, end, 'in'|'out')]"""
    n = len(frames)
    if n <= step:
        return []
    sign = []
    for i in range(n - step):
        t0, t1 = i / fps, (i + step) / fps
        if any(t0 <= c <= t1 for c in cuts):
            sign.append(0)
        else:
            sign.append(zoom_step(frames[i], frames[i + step]))
    out = []
    for kind, v in (("in", 1), ("out", -1)):
        out += [(a, b, kind) for a, b in _runs([x == v for x in sign], fps, min_s)]
    return sorted(out)


def loudness(audio, sr=SR, frame=FRAME):
    n = int(sr * frame)
    k = len(audio) // n
    if k == 0:
        return np.zeros(0)
    return np.sqrt((audio[: k * n].reshape(k, n).astype("float64") ** 2).mean(axis=1))


def sound_hits(rms, frame=FRAME, jump_db=9.0, before_s=0.5, min_gap=0.4):
    """Sudden loud hits (impacts, meme sounds, bangs, shouts): >= jump_db louder than the half
    second before, within 0.1 s, and in the loud half of the Short -> [seconds]."""
    if len(rms) < 3 or rms.max() <= 1e-4:
        return []
    db = 20 * np.log10(rms + 1e-6)
    loud = float(np.percentile(db, 50))
    w = max(2, int(before_s / frame))
    hits = []
    for i in range(2, len(db) - 1):
        if db[i] < db[i + 1] or db[i] < loud or db[i] - db[i - 2] < jump_db / 2:
            continue
        if db[i] - float(np.median(db[max(0, i - w):i - 1])) >= jump_db:
            t = round(i * frame, 2)
            if not hits or t - hits[-1] >= min_gap:
                hits.append(t)
    return hits


def loud_share(rms):
    """Share of the Short with clear sound (speech / music / effects), 0..1."""
    if len(rms) == 0 or rms.max() <= 1e-4:
        return 0.0
    return round(float((rms > 0.1 * rms.max()).mean()), 2)


def payoff_time(rms, frame=FRAME):
    """Loudest half-second after the first second: where the payoff probably is."""
    if len(rms) < int(2 / frame):
        return None
    win = max(1, int(0.5 / frame))
    smooth = np.convolve(rms, np.ones(win) / win, mode="same")
    lo = int(1.0 / frame)
    return round((lo + int(np.argmax(smooth[lo:]))) * frame, 2)


def summary(duration, cuts, freezes, shakes, zooms, hits, share):
    d = max(duration, 0.1)
    return {
        "duration_s": round(duration, 1),
        "cuts": len(cuts),
        "cuts_per_10s": round(len(cuts) * 10 / d, 1),
        "first_cut_s": cuts[0] if cuts else "",
        "zooms": len(zooms),
        "zoom_times": " ".join(f"{a}{'+' if k == 'in' else '-'}" for a, _, k in zooms[:12]),
        "shakes": len(shakes),
        "freezes": len(freezes),
        "sound_hits": len(hits),
        "hit_times": " ".join(str(t) for t in hits[:20]),
        "loud_share": share,
    }


# --- piece 4: energy curve + ending ---------------------------------------------------------------

def energy_curve(diffs, fps, rms, cuts, duration, frame=FRAME):
    """Energy per second, 0-9: motion (absolute: mean frame change / 12, capped) 40%, loudness
    (within this Short: 0 = its quietest 10%, 1 = its loudest 10%) 40%, cuts in that second 20%."""
    n = max(1, int(np.ceil(duration)))
    out = []
    if len(rms):
        db = 20 * np.log10(rms + 1e-6)
        lo, hi = np.percentile(db, 10), np.percentile(db, 90)
    for sec in range(n):
        m = diffs[int(sec * fps):int((sec + 1) * fps)]
        motion = min(1.0, float(np.median(m)) / 12) if len(m) else 0.0
        loud = 0.0
        if len(rms) and hi > lo:
            a = db[int(sec / frame):int((sec + 1) / frame)]
            loud = float(np.clip((a.mean() - lo) / (hi - lo), 0, 1)) if len(a) else 0.0
        c = min(3, sum(1 for t in cuts if sec <= t < sec + 1)) / 3
        out.append(int(round(9 * (0.4 * motion + 0.4 * loud + 0.2 * c))))
    return out


def energy_info(curve):
    """-> energy (digits per second), peak second, shape, hook energy (first 2 s)."""
    if not curve:
        return {"energy": "", "energy_peak_s": "", "energy_shape": "", "hook_energy": ""}
    third = max(1, len(curve) // 3)
    first, last = np.mean(curve[:third]), np.mean(curve[-third:])
    shape = "front_loaded" if first > 1.2 * last + 0.3 else "build_up" if last > 1.2 * first + 0.3 else "flat"
    return {"energy": "".join(str(x) for x in curve), "energy_peak_s": int(np.argmax(curve)),
            "energy_shape": shape, "hook_energy": round(float(np.mean(curve[:2])), 1)}


def ending_type(frames, fps, diffs, rms, duration, payoff, frame=FRAME):
    """How the Short ends:
      loop          the last frame looks like one of the first 0.5 s (replay has no jump)
      fade_out      picture or sound fades away in the last 0.5 s
      cut_on_payoff ends <= 1.5 s after the payoff (loudest moment)
      still_end     the last 0.5 s is a held / frozen frame
      runs_on       keeps going > 1.5 s after the payoff
    -> (type, seconds after the payoff)"""
    after = round(duration - payoff, 1) if payoff is not None else ""
    if len(frames) >= 4:
        head = frames[:max(1, int(0.5 * fps))]
        if min(float(np.abs(f - frames[-1]).mean()) for f in head) < 6:
            return "loop", after
        bright = frames.mean(axis=(1, 2))
        if bright[-1] < 0.4 * max(1.0, float(np.median(bright))):
            return "fade_out", after
    if len(rms) > int(2 / frame):
        db = 20 * np.log10(rms + 1e-6)
        if db[-int(0.5 / frame):].mean() < float(np.median(db)) - 15:
            return "fade_out", after
    if after != "" and after <= 1.5:
        return "cut_on_payoff", after
    if len(diffs) >= int(0.5 * fps) and float(np.mean(diffs[-int(0.5 * fps):])) < 0.6:
        return "still_end", after
    return "runs_on", after


# --- piece 2: song --------------------------------------------------------------------------------

SONG_LINE = re.compile(r"(?im)^\s*(?:[♪♫🎵🎶]+\s*(?:(?:song|music|track|audio|sound)\s*[:\-–—]\s*)?|(?:song|music|track|audio|sound)\s*[:\-–—]\s*)(.+)$")


def song_from_info(info):
    """(song, artist) from yt-dlp's video info: YouTube's own music data (track / artists) first,
    else a 'Song: ...' / '♪ ...' line in the description. ('', '') if none."""
    info = info or {}
    track = (info.get("track") or "").strip()
    artist = info.get("artists") or info.get("artist") or info.get("creator") or ""
    if isinstance(artist, list):
        artist = ", ".join(a for a in artist if a)
    if track:
        return clean_song(track[:80], str(artist).strip()[:60])
    m = SONG_LINE.search(info.get("description") or "")
    if m:
        text = re.sub(r"https?://\S+|#\S+", "", m.group(1)).strip(" -–—|")
        if 2 <= len(text) <= 100:
            for sep in (" - ", " – ", " — ", " by "):
                if sep in text:
                    a, b = text.split(sep, 1)
                    return clean_song(a.strip()[:80], b.strip()[:60])
            return clean_song(text[:80])
    return "", ""


JUNK_SONG = re.compile(r"(?i)^(tiktok|instagram|youtube|spotify|apple music|soundcloud|original sound|"
                       r"original audio|link|in bio|none|unknown|n/?a)\b|[:@]$|https?://")


def clean_song(song, artist=""):
    """('', '') for things that aren't a song name: 'TikTok:', 'original sound', a link, '@user'."""
    song, artist = (song or "").strip(), (artist or "").strip()
    if not song or JUNK_SONG.search(song) or song.startswith("@"):
        return "", ""
    return song, artist


def song_key(song, artist):
    return re.sub(r"[^a-z0-9]+", " ", f"{song} {artist}".lower()).strip()


def sounds_from_styles(style_rows, now):
    """Songs used by the studied top Shorts -> Sounds tab records, best first.
    score = number of Shorts x log10(their total views)."""
    agg = {}
    for r in style_rows:
        if r.get("source") == "gap":
            continue
        song, artist = clean_song(str(r.get("song") or ""), r.get("song_artist", ""))
        src = "auto"
        if not song:   # Gemini's guess from listening (piece 5), ranked below YouTube's own data
            song, artist = guess_song(r.get("music_guess"))
            src = "gemini_guess"
        if not song:
            continue
        k = song_key(song, artist)
        a = agg.setdefault(k, {"key": k, "song": song, "artist": artist, "uses": 0, "source": src,
                               "total_views": 0, "example_url": r.get("url", ""), "_best": -1})
        if src == "auto":
            a["source"] = "auto"
        v = _views(r)
        a["uses"] += 1
        a["total_views"] += v
        if v > a["_best"]:
            a["_best"], a["example_url"] = v, r.get("url", "")
    out = []
    for a in agg.values():
        a.pop("_best")
        a["score"] = round(a["uses"] * np.log10(1 + a["total_views"]) * (1 if a["source"] == "auto" else 0.5), 1)
        a["updated_at"] = now
        out.append(a)
    return sorted(out, key=lambda a: -a["score"])


def music_pick(sound_rows, clip_id, top=5):
    """A song for one clip from the Sounds tab: the owner's own picks and the top `top` auto songs,
    spread over clips (same clip -> same song). '' when the tab is empty."""
    def score(r):
        try:
            return float(r.get("score") or 0)
        except ValueError:
            return 0.0
    rows = [r for r in sound_rows if str(r.get("song") or "").strip()]
    owner = [r for r in rows if r.get("source") == "owner"]
    auto = sorted([r for r in rows if r.get("source") != "owner"],
                  key=lambda r: (r.get("source") == "auto", score(r)), reverse=True)[:top]
    pool = owner + auto
    if not pool:
        return ""
    import hashlib
    r = pool[int(hashlib.sha1(str(clip_id).encode()).hexdigest(), 16) % len(pool)]
    artist = str(r.get("artist") or "").strip()
    return f"{r['song']}" + (f" - {artist}" if artist else "")


# --- piece 3: hook library ------------------------------------------------------------------------

def hooks_from_research(research_rows, now, top_n=100):
    """The hook text on screen of the top Shorts (Researcher's Gemini tags) -> Hooks tab, by views."""
    best = {}
    for r in research_rows:
        try:
            f = json.loads(r.get("features") or "{}") or {}
        except (ValueError, TypeError):
            continue
        text = str(f.get("hook_text_on_screen") or "").strip()
        vid = str(r.get("video_id") or "")
        if not text or not vid or text.lower() in ("none", "n/a"):
            continue
        if _views(r) > _views(best.get(vid, {})):
            best[vid] = {"video_id": vid, "hook_text": text[:120], "hook_kind": f.get("hook_text_kind", ""),
                         "format": f.get("format", ""), "views": _views(r), "breakout": r.get("breakout", ""),
                         "title": r.get("title", ""), "url": r.get("url", ""), "updated_at": now}
    return sorted(best.values(), key=lambda h: -h["views"])[:top_n]


# --- ffmpeg (Colab) ------------------------------------------------------------------------------

def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    j = json.loads(p.stdout or "{}")
    dur = float((j.get("format") or {}).get("duration") or 0)
    audio = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    return dur, audio


def read_audio(path):
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR),
                        "-f", "s16le", "-"], capture_output=True, timeout=300)
    return np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768.0


def grid(path, out, fps, width, tile, start=0.0, duration=None):
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", str(path)]
    if duration:
        cmd += ["-t", f"{duration:.2f}"]
    cmd += ["-vf", f"fps={fps},scale={width}:-2,tile={tile}", "-frames:v", "1", "-q:v", "4", str(out)]
    subprocess.run(cmd, capture_output=True, timeout=300)
    return Path(out).exists()


def grids(path, folder, vid, duration, payoff):
    """Overview (2 fps, 8x4 per image), hook (first 2 s at 10 fps) and payoff (+-1 s at 10 fps)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    per = 32 / GRID_FPS
    for k in range(max(1, int(np.ceil(duration / per)))):
        f = folder / f"{vid}_all{k + 1}.jpg"
        if grid(path, f, GRID_FPS, 180, "8x4", start=k * per, duration=per):
            made.append(f.name)
    f = folder / f"{vid}_hook.jpg"
    if grid(path, f, FAST_FPS, 270, "5x4", 0, 2.0):
        made.append(f.name)
    if payoff is not None:
        f = folder / f"{vid}_payoff.jpg"
        if grid(path, f, FAST_FPS, 270, "5x4", max(0.0, payoff - 1.0), 2.0):
            made.append(f.name)
    return made


def measure(path, grid_dir=None, vid="clip"):
    """-> dict of measurements (+ 'grids': file names) for one video file."""
    from lib.reframe import read_gray
    duration, has_audio = probe(path)
    frames, fps = read_gray(path, MOTION_FPS, 96)
    diffs = frame_diffs(frames)
    cuts = cuts_from_diffs(diffs, fps)
    freezes = freeze_spans(diffs, fps)
    shakes = shake_spans(shifts(frames), fps)
    k = MOTION_FPS // FAST_FPS
    zooms = zoom_spans(frames[::k], fps / k, cuts=cuts)
    rms = loudness(read_audio(path)) if has_audio else np.zeros(0)
    out = summary(duration, cuts, freezes, shakes, zooms, sound_hits(rms), loud_share(rms))
    out["cut_times"] = " ".join(str(t) for t in cuts[:20])
    payoff = payoff_time(rms)
    out["payoff_s"] = payoff if payoff is not None else ""
    out.update(energy_info(energy_curve(diffs, fps, rms, cuts, duration)))
    out["ending"], out["end_after_payoff_s"] = ending_type(frames, fps, diffs, rms, duration, payoff)
    if grid_dir:
        out["grids"] = " ".join(grids(path, grid_dir, vid, duration, payoff))
    return out


# --- piece 5: speech, sound effects, Gemini style card, gap list ----------------------------------

def speech_stats(words, duration):
    """From Whisper words: how much is said, how fast, the first spoken line (words until the
    first pause >= 0.5 s, max 12) and when speech starts."""
    if not words:
        return {"speech_words": 0, "words_per_s": 0.0, "first_line": "", "first_word_s": ""}
    line = [words[0]["word"]]
    for a, b in zip(words, words[1:]):
        if b["start"] - a["end"] >= 0.5 or len(line) >= 12:
            break
        line.append(b["word"])
    talk = max(0.1, min(duration, words[-1]["end"]) - words[0]["start"])
    return {"speech_words": len(words), "words_per_s": round(len(words) / talk, 1),
            "first_line": " ".join(line)[:120], "first_word_s": round(words[0]["start"], 2)}


def sfx_from_hits(hits, words, pad=0.12):
    """Sound hits that don't start a word = sound effects / impacts (not speech)."""
    starts = [w["start"] for w in words or []]
    return [h for h in hits if not any(abs(h - s) <= pad or w["start"] - pad <= h <= w["end"]
                                       for s, w in zip(starts, words or []))]


SKILL_KEYS = None


def skill_keys():
    global SKILL_KEYS
    if SKILL_KEYS is None:
        from lib.skills import SKILLS
        SKILL_KEYS = list(SKILLS)
    return SKILL_KEYS


def card_schema():
    s = lambda d: {"type": "STRING", "description": d}
    return {"type": "OBJECT", "properties": {
        "caption_style": {"type": "STRING", "enum": ["none", "word_by_word", "phrase", "sentence"]},
        "caption_words": {"type": "INTEGER", "description": "words shown at once in a caption (0 = none)"},
        "caption_position": {"type": "STRING", "enum": ["none", "top", "middle", "bottom"]},
        "caption_look": s("font look, colours (hex if you can), outline / box, keyword colour"),
        "caption_animation": s("how captions appear: pop, bounce, typewriter, fade, none"),
        "hook_text": s("exact big text on screen in the first 2 s, '' if none"),
        "hook_look": s("how that hook text looks and animates"),
        "layout": {"type": "STRING", "enum": ["full_vertical", "blurred_background", "black_bars",
                                               "split_screen_facecam", "other"]},
        "effects": {"type": "ARRAY", "items": s("one visible effect with when it happens, e.g. 'zoom punch-in 1.2x on the crash at 6 s'")},
        "sfx_types": {"type": "ARRAY", "items": {"type": "STRING", "enum": [
            "impact", "whoosh", "riser", "record_scratch", "meme_sound", "ding", "boom", "bleep", "other"]}},
        "music_type": {"type": "STRING", "enum": ["none", "phonk", "hype_edm", "trap_hiphop", "cinematic",
                                                  "lofi_chill", "meme_song", "pop", "other"]},
        "music_guess": s("song title - artist if you recognise the music, else ''"),
        "tricks": {"type": "ARRAY", "items": {"type": "STRING", "enum": skill_keys()}},
        "new_tricks": {"type": "ARRAY", "items": s("a visible editing trick NOT in the tricks list, 2-5 words")},
        "why_it_works": s("one sentence: what in the editing keeps people watching"),
    }, "required": ["caption_style", "layout", "tricks", "why_it_works"]}


CARD_PROMPT = """You are studying how a viral GTA 6 YouTube Short is EDITED (not what happens in it).
The images are frame grids of the Short: the first 2 seconds at 10 frames per second, the loudest
moment (payoff) at 10 fps, and the whole Short at 2 fps (left to right, top to bottom).
Measured numbers: {numbers}
Transcript (Whisper): {transcript}
Describe the editing exactly: captions (style, words at once, position, look, animation), the hook
text and its look, layout, every visible effect with its time, the kinds of sound effects (the
sound-effect times above are loud hits that are not speech), the music type and, only if you
really recognise it, the song. `tricks`: every trick from the list the Short clearly uses;
`new_tricks`: other visible tricks not in the list. Answer in JSON."""


def card_numbers(row):
    keys = ("duration_s", "cuts_per_10s", "cut_times", "zoom_times", "shakes", "freezes", "sfx_times",
            "energy", "energy_shape", "ending", "payoff_s", "words_per_s")
    return ", ".join(f"{k}={row.get(k)}" for k in keys if row.get(k) not in (None, ""))


def card_fields(card):
    """Flat Styles columns from a Gemini card."""
    c = card or {}
    return {"card": json.dumps(c, ensure_ascii=False)[:4000],
            "caption_style": c.get("caption_style", ""), "caption_words": c.get("caption_words", ""),
            "tricks": " ".join(c.get("tricks") or []), "new_tricks": " | ".join(c.get("new_tricks") or [])[:300],
            "music_guess": str(c.get("music_guess") or "")[:100],
            "card_summary": str(c.get("why_it_works") or "")[:300]}


def guess_song(text):
    """'Title - Artist' -> (title, artist)."""
    text = (text or "").strip().strip('"')
    if not text or text.lower() in ("none", "unknown", "n/a"):
        return "", ""
    for sep in (" - ", " – ", " — ", " by "):
        if sep in text:
            a, b = text.split(sep, 1)
            return clean_song(a.strip()[:80], b.strip()[:60])
    return clean_song(text[:80])


def _wmedian(vals, weights):
    pairs = sorted((v, w) for v, w in zip(vals, weights) if v is not None)
    if not pairs:
        return None
    total, acc = sum(w for _, w in pairs), 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0]


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


NUMBERS = {   # key -> (name, how to read it from a Styles row)
    "cuts_per_10s": ("cuts per 10 s", lambda r: _num(r.get("cuts_per_10s"))),
    "zooms_per_10s": ("zooms per 10 s", lambda r: (_num(r.get("zooms")) or 0) * 10 / max(1, _num(r.get("duration_s")) or 1)),
    "sfx_per_10s": ("sound effects per 10 s", lambda r: (_num(r.get("sfx_count")) or 0) * 10 / max(1, _num(r.get("duration_s")) or 1)
                    if r.get("sfx_count") not in (None, "") else None),
    "hook_energy": ("energy in the first 2 s (0-9)", lambda r: _num(r.get("hook_energy"))),
    "words_per_s": ("words per second", lambda r: _num(r.get("words_per_s"))),
    "duration_s": ("length (s)", lambda r: _num(r.get("duration_s"))),
    "first_cut_s": ("first cut (s)", lambda r: _num(r.get("first_cut_s"))),
}


def gap_rows(style_rows, now, min_shorts=5, build_share=0.2, differ=1.5, formats=STUDY_FORMATS):
    """Theirs (studied top Shorts, weighted by log views, per format) vs ours (our rendered clips)
    -> Styles rows video_id 'gap:<format>:<key>', source 'gap'. status:
       BUILD NEXT  a trick >= build_share of them use (weighted) that we can't do yet
       NEW TRICK   a trick Gemini named outside our list, in >= 2 of their Shorts
       HAVE IT     a trick >= build_share use that we can already do
       DIFFERENT   a number where theirs and ours differ by >= differ x
       SAME        a number within that range
    Only the formats we make (2 Dec: skits studied on the first run made a skit-vs-ours list), plus
    an 'all' group of every studied Short of those formats (enough Shorts long before each format has 5)."""
    from lib.skills import SKILLS
    top = [r for r in style_rows if r.get("source") == "top" and str(r.get("status", "")).startswith("studied")
           and (not formats or r.get("format") in formats)]
    ours = [r for r in style_rows if r.get("source") == "ours" and str(r.get("status", "")).startswith("studied")]
    out = []
    groups = {}
    for r in top:
        groups.setdefault(r.get("format") or "unknown", []).append(r)
    if len(groups) > 1:
        groups["all"] = list(top)
    for fmt, rows in sorted(groups.items()):
        if len(rows) < min_shorts:
            continue
        w = [np.log10(10 + _views(r)) for r in rows]
        carded = [(r, wi) for r, wi in zip(rows, w) if r.get("card")]
        ctot = sum(wi for _, wi in carded)
        if len(carded) >= min_shorts:
            for key, (name, _, have) in SKILLS.items():
                share = sum(wi for r, wi in carded if key in str(r.get("tricks", "")).split()) / ctot
                if share >= build_share:
                    out.append(_gap(fmt, key, f"{name}: {round(100 * share)}% of top {fmt} Shorts",
                                    "HAVE IT" if have else "BUILD NEXT", share, len(carded), now))
            names = {}
            for r, _ in carded:
                for t in {x.strip().lower() for x in str(r.get("new_tricks", "")).split("|") if x.strip()}:
                    names[t] = names.get(t, 0) + 1
            for t, n in sorted(names.items(), key=lambda x: -x[1])[:5]:
                if n >= 2:
                    out.append(_gap(fmt, "new:" + re.sub(r"[^a-z0-9]+", "_", t)[:30],
                                    f"new trick '{t}': {n} of {len(carded)} top {fmt} Shorts", "NEW TRICK",
                                    n / len(carded), len(carded), now))
        for key, (name, get) in NUMBERS.items():
            theirs = _wmedian([get(r) for r in rows], w)
            mine = [v for v in (get(r) for r in ours) if v is not None]
            if theirs is None:
                continue
            our = float(np.median(mine)) if mine else None
            if our is None:
                status, text = "NO DATA", f"{name}: theirs {theirs:.1f}, ours not measured yet"
            else:
                hi, lo = max(theirs, our), min(theirs, our)
                status = "DIFFERENT" if (lo <= 0 and hi >= 0.5) or (lo > 0 and hi / lo >= differ) else "SAME"
                text = f"{name}: theirs {theirs:.1f} vs ours {our:.1f}"
            out.append(_gap(fmt, key, text, status, theirs, len(rows), now))
        for key in ("ending", "energy_shape"):
            vals = [(r.get(key), wi) for r, wi in zip(rows, w) if r.get(key)]
            if vals:
                best = max({v for v, _ in vals}, key=lambda v: sum(wi for x, wi in vals if x == v))
                share = sum(wi for x, wi in vals if x == best) / sum(wi for _, wi in vals)
                ourv = [r.get(key) for r in ours if r.get(key)]
                our_best = max(set(ourv), key=ourv.count) if ourv else "not measured yet"
                out.append(_gap(fmt, key, f"{key}: theirs mostly {best} ({round(100 * share)}%), ours mostly {our_best}",
                                "SAME" if our_best == best else ("NO DATA" if not ourv else "DIFFERENT"), share, len(rows), now))
    order = {"BUILD NEXT": 0, "NEW TRICK": 1, "DIFFERENT": 2, "HAVE IT": 3, "SAME": 4, "NO DATA": 5}
    return sorted(out, key=lambda g: (order.get(g["status"], 9), g["format"]))


def stale_gaps(existing_rows, new_gaps, now):
    """Gap rows already in the sheet that this run didn't produce -> status OLD (kept, not deleted)."""
    fresh = {g["video_id"] for g in new_gaps}
    return [{"video_id": r["video_id"], "status": "OLD", "studied_at": now} for r in existing_rows
            if str(r.get("video_id", "")).startswith("gap:") and r["video_id"] not in fresh and r.get("status") != "OLD"]


def _gap(fmt, key, text, status, value, n, now):
    return {"video_id": f"gap:{fmt}:{key}", "source": "gap", "format": fmt, "title": text,
            "views": round(float(value), 2), "status": status, "cuts": n, "studied_at": now}


def ours_to_study(batch_rows, studied_ids, limit=10):
    """Our rendered clips still in Drive, not studied yet, newest first."""
    rows = [r for r in batch_rows if r.get("render_status") == "done" and r.get("output_path")
            and str(r.get("batch_id")) not in studied_ids]
    rows.sort(key=lambda r: str(r.get("batch_id")), reverse=True)
    return rows[:limit]


def transcript_text(words, title="", url=""):
    """What a Short says, for Claude to read in chat: words with times, then the plain text."""
    head = "\n".join(x for x in (title, url) if x)
    if not words:
        return (head + "\n\n" if head else "") + "(no speech)\n"
    timed, line = [], []
    for w in words:
        line.append(f"[{w['start']:.1f}] {w['word']}")
        if len(line) == 8:
            timed.append(" ".join(line))
            line = []
    if line:
        timed.append(" ".join(line))
    plain = " ".join(w["word"] for w in words)
    return (head + "\n\n" if head else "") + "WORDS WITH TIMES (s):\n" + "\n".join(timed) + \
        "\n\nPLAIN TEXT:\n" + plain + "\n"
