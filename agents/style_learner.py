"""Style Learner (Colab): study how the top GTA 6 Shorts are edited -> Styles tab + frame grids.

Owner (1 Dec): every batch, the top Shorts by views that the Researcher + Scout found (Research tab;
Scout's Shorts are in it via the fresh tier), of the formats we make (2 Dec: no skits), not studied
yet, are downloaded (<= 720p), studied and deleted right after:
  - measured (lib/styles.measure): cuts, zoom, shake, freeze, sudden sound hits, loud share, energy
    per second, ending type; frame grids saved to Drive `GTA6 Clipper/_styles/<date>/`
  - song from YouTube's data (yt-dlp info)
  - piece 5: Whisper words (settings style_learner.whisper_model) -> speech speed, first spoken line,
    sound effects = hits that don't start a word; Gemini style card (Flash-Lite, own budget, counter in
    Drive) reads the grids + numbers + transcript -> captions, hook look, layout, effects, sound
    effect types, music type + guess, tricks (lib/skills keys) + new tricks
Our own rendered clips (Batch rows still in Drive) are measured the same way (source = ours, no
Gemini card), and the gap list compares theirs vs ours (Styles rows video_id gap:<format>:<key>).
Each run also refreshes the Sounds tab (songs; the Renderer names one per clip) and the Hooks tab.
Never fails the render run: any problem is printed and that Short skipped.

    python -m agents.style_learner     (env CLIPPER_STYLES = how many, default settings per_run; 0 = skip)
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from agents.render_batch import cookie_args, is_bot_block
from lib import sheets, styles
from lib.config import load_settings
from lib.schema import TABS

TAB = "Styles"
FORMAT = "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720][vcodec!=none]/bv*+ba/b[vcodec!=none]"


def download(url, path, js=None):
    """Video + its info (<id>.info.json next to it: song, description). '' when it worked."""
    cmd = [sys.executable, "-m", "yt_dlp", "-f", FORMAT, "--merge-output-format", "mp4", "--write-info-json",
           "--no-playlist", "--no-warnings", "--no-progress", "-o", str(path)]
    if js:
        cmd += ["--js-runtimes", js]
    p = subprocess.run(cmd + cookie_args() + [url], capture_output=True, text=True, timeout=600)
    if p.returncode == 0 and Path(path).exists():
        return ""
    return ((p.stderr or p.stdout).strip().splitlines() or ["download failed"])[-1]


class Helpers:
    """Whisper + Gemini, loaded only when first needed; either may be missing (then skipped)."""

    def __init__(self, cfg, usage_path):
        self.cfg, self.usage_path = cfg, usage_path
        self._whisper, self._gemini = None, None

    def words(self, path):
        if self._whisper is False:
            return None
        try:
            if self._whisper is None:
                from agents.render_batch import Transcriber
                self._whisper = Transcriber(self.cfg.get("whisper_model", "large-v3"))
            return self._whisper.words(path)[0]
        except Exception as e:
            self._whisper = False
            print(f"  note: Whisper not available ({str(e)[:100]}): no transcripts this run")
            return None

    def gemini(self):
        if self._gemini is False:
            return None
        if self._gemini is None:
            try:
                from lib.gemini import Gemini, Usage
                g = self.cfg.get("gemini", {})
                self._gemini = Gemini(g.get("models", ["gemini-flash-lite-latest"]), g.get("daily_budget", 30),
                                      "style_learner", usage=Usage(self.usage_path),
                                      requests_per_minute=g.get("requests_per_minute", 10))
            except Exception as e:
                self._gemini = False
                print(f"  note: no Gemini style cards this run ({str(e)[:140]})")
                return None
        return self._gemini


def image_part(path):
    return {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(Path(path).read_bytes()).decode()}}


def style_card(gem, row, folder, words):
    """One Gemini call: grids + numbers + transcript -> card dict (None when out of budget / failed)."""
    from lib.gemini import BudgetReached, GeminiError
    vid = row["video_id"]
    names = [f"{vid}_hook.jpg", f"{vid}_payoff.jpg", f"{vid}_all1.jpg", f"{vid}_all2.jpg"]
    parts = [image_part(Path(folder) / n) for n in names if (Path(folder) / n).exists()]
    if not parts or gem.remaining() <= 0:
        return None
    text = " ".join(f"[{w['start']:.1f}] {w['word']}" for w in (words or [])[:250]) or "(no speech)"
    prompt = styles.CARD_PROMPT.format(numbers=styles.card_numbers(row), transcript=text)
    try:
        card, _ = gem.generate_json(parts, prompt, styles.card_schema(), temperature=0.2,
                                    media_resolution="MEDIA_RESOLUTION_MEDIUM")
        return card if isinstance(card, dict) else None
    except BudgetReached:
        return None
    except GeminiError as e:
        print(f"  note: style card failed for {vid} ({str(e)[:100]})")
        return None


def add_speech(row, path, helpers, hits, folder=None):
    """Whisper words -> speech stats + sound effects (hits that don't start a word) + the full
    transcript saved as <id>.transcript.txt next to the grids (so Claude can read it in chat)."""
    words = helpers.words(path)
    if words is None:
        return None
    row.update(styles.speech_stats(words, float(row.get("duration_s") or 0)))
    sfx = styles.sfx_from_hits(hits, words)
    row["sfx_count"], row["sfx_times"] = len(sfx), " ".join(str(t) for t in sfx[:20])
    if folder:
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            (Path(folder) / f"{row['video_id']}.transcript.txt").write_text(
                styles.transcript_text(words, row.get("title", ""), row.get("url", "")), encoding="utf-8")
        except OSError as e:
            print(f"  note: transcript not saved ({str(e)[:80]})")
    return words


def _hits(row):
    return [float(t) for t in str(row.get("hit_times") or "").split()]


def study(r, folder, js=None, now=None, helpers=None):
    """One top Short -> Styles row. The video is always deleted."""
    vid = str(r["video_id"])
    row = {"video_id": vid, "source": "top", "url": r.get("url", ""), "title": r.get("title", ""),
           "channel_title": r.get("channel_title", ""), "views": r.get("views", ""),
           "format": styles.fmt_of(r), "studied_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{vid}.mp4"
        err = download(r["url"], path, js)
        if err:
            row["status"] = "download_failed: " + err[:100]
            return row, err
        info_path = Path(tmp) / f"{vid}.info.json"
        try:
            info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
        except ValueError:
            info = {}
        row["song"], row["song_artist"] = styles.song_from_info(info)
        try:
            row.update(styles.measure(path, folder, vid))
            row["status"] = "studied"
        except Exception as e:  # one bad file never stops the run
            row["status"] = "measure_failed: " + str(e)[:100]
            return row, ""
        if helpers:
            words = add_speech(row, path, helpers, _hits(row), folder)
            gem = helpers.gemini()
            card = style_card(gem, row, folder, words) if gem else None
            if card:
                row.update(styles.card_fields(card))
    return row, ""


def study_ours(b, folder, helpers, now):
    """One of our rendered clips (still in Drive) -> Styles row, source = ours (no Gemini card)."""
    path = Path(str(b.get("output_path")))
    row = {"video_id": str(b["batch_id"]), "source": "ours", "title": b.get("title", ""),
           "channel_title": b.get("brand", ""), "format": "ours", "studied_at": now}
    if not path.exists():
        row["status"] = "missing (deleted after posting?)"
        return row
    try:
        row.update(styles.measure(path, folder, row["video_id"]))
        row["status"] = "studied"
        if helpers:
            add_speech(row, path, helpers, _hits(row), folder)
    except Exception as e:
        row["status"] = "measure_failed: " + str(e)[:100]
    return row


def update_library(ss, research, now=None):
    """Sounds tab (songs the studied Shorts use) + Hooks tab (top Shorts' hook text). Never fails."""
    now = now or datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        sheets.ensure_tab(ss, "Sounds", TABS["Sounds"])
        sounds = styles.sounds_from_styles(sheets.read_records(ss.worksheet(TAB)), now)
        if sounds:
            sheets.upsert_rows(ss.worksheet("Sounds"), TABS["Sounds"], "key", sounds, preserve=("source",))
        top = ", ".join(f"{s['song']} ({s['uses']}x)" for s in sounds[:5]) or "none found yet"
        print(f"Sounds: {len(sounds)} songs from the top Shorts. Top: {top}")
    except Exception as e:
        print(f"Sounds tab skipped ({str(e)[:120]}).")
    try:
        sheets.ensure_tab(ss, "Hooks", TABS["Hooks"])
        hooks = styles.hooks_from_research(research, now)
        if hooks:
            sheets.upsert_rows(ss.worksheet("Hooks"), TABS["Hooks"], "video_id", hooks)
        print(f"Hooks: {len(hooks)} hook texts of the top Shorts.")
    except Exception as e:
        print(f"Hooks tab skipped ({str(e)[:120]}).")


def update_gaps(ws, cfg, now):
    """Theirs vs ours -> gap rows in the Styles tab + the top ones in the log. Never fails."""
    try:
        existing = sheets.read_records(ws)
        gaps = styles.gap_rows(existing, now, cfg.get("gap_min_shorts", 5),
                               formats=tuple(cfg.get("formats") or styles.STUDY_FORMATS))
        old = styles.stale_gaps(existing, gaps, now)
        if gaps or old:
            sheets.upsert_rows(ws, TABS[TAB], "video_id", gaps + old)
        top = [g for g in gaps if g["status"] in ("BUILD NEXT", "NEW TRICK", "DIFFERENT")][:8]
        print(f"Gap list: {len(gaps)} rows" + (":" if top else " (nothing to change yet)."))
        for g in top:
            print(f"  {g['status']:10} [{g['format']}] {g['title']}")
    except Exception as e:
        print(f"Gap list skipped ({str(e)[:120]}).")


def main():
    settings = load_settings()
    cfg = settings.get("style_learner", {})
    n = int(os.environ.get("CLIPPER_STYLES", cfg.get("per_run", 30)) or 0)
    if n <= 0:
        print("Style Learner: skipped (CLIPPER_STYLES=0).")
        return 0
    out_root = os.environ.get("CLIPPER_OUTPUT_DIR", settings["render"]["output_dir"])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        ss = sheets.open_sheet(sheets.get_client(), settings["sheet"]["id"])
        research = sheets.read_records(ss.worksheet("Research"))
        sheets.ensure_tab(ss, TAB, TABS[TAB])
        ws = ss.worksheet(TAB)
        done = {str(r.get("video_id")) for r in sheets.read_records(ws)
                if str(r.get("status", "")).startswith("studied")}
    except Exception as e:
        print(f"Style Learner: sheet not readable ({str(e)[:120]}).")
        return 0
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    folder = Path(out_root) / "_styles" / day
    helpers = Helpers(cfg, Path(out_root) / "_styles" / "gemini_usage.json")
    picks = styles.pick_new(research, done, cfg.get("top_n", 100), n,
                            tuple(cfg.get("formats") or styles.STUDY_FORMATS))
    js = os.environ.get("YTDLP_JS_RUNTIME")
    rows, ok = [], 0
    if not picks:
        print("Style Learner: no new top Shorts to study.")
    for i, r in enumerate(picks, 1):
        row, err = study(r, folder, js, now, helpers)
        rows.append(row)
        if row.get("status") == "studied":
            ok += 1
            song = f", song: {row['song']}" if row.get("song") else ""
            card = f"\n      card: {row['card_summary']}" if row.get("card_summary") else ""
            print(f"  {i:02d} {row['video_id']} [{row.get('format')}]: {row['duration_s']} s, "
                  f"{row['cuts_per_10s']} cuts/10s, zooms {row['zooms']}, shakes {row['shakes']}, "
                  f"freezes {row['freezes']}, sound effects {row.get('sfx_count', '?')}, "
                  f"{row.get('words_per_s', '?')} words/s, energy {row.get('energy_shape')}, "
                  f"ending {row.get('ending')}{song}{card}")
        else:
            print(f"  {i:02d} {row['video_id']}: {row['status']}")
        if err and is_bot_block(err):
            print("  YouTube's bot check: stopping (restart the runtime and run again).")
            break
    # our own rendered clips, so the gap list can compare theirs vs ours
    try:
        mine = styles.ours_to_study(sheets.read_records(ss.worksheet("Batch")),
                                    done | {r["video_id"] for r in rows}, int(cfg.get("ours_per_run", 10)))
    except Exception as e:
        mine = []
        print(f"note: our clips not studied ({str(e)[:100]})")
    for b in mine:
        row = study_ours(b, folder, helpers, now)
        rows.append(row)
        extra = (f", {row['cuts_per_10s']} cuts/10s, ending {row.get('ending')}"
                 if row["status"] == "studied" else "")
        print(f"  ours {row['video_id']}: {row['status']}{extra}")
    try:
        if rows:
            sheets.upsert_rows(ws, TABS[TAB], "video_id", rows)
    except Exception as e:
        print(f"Style Learner: could not write the Styles tab ({str(e)[:120]}).")
    update_gaps(ws, cfg, now)
    update_library(ss, research, now)
    if helpers._gemini:
        print(f"Gemini style cards: {helpers._gemini.calls_this_run} calls this run, "
              f"{helpers._gemini.remaining()} left today.")
    print(f"Style Learner: studied {ok}/{len(picks)} new top Shorts + {len(mine)} of ours -> Styles tab, "
          f"grids in {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
