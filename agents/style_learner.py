"""Style Learner (Colab): study how the top GTA 6 Shorts are edited -> Styles tab + frame grids.

Piece 1 of the Style Learner (owner, 1 Dec): every batch, the top Shorts by views that the
Researcher + Scout found (Research tab; Scout's Shorts are in it via the fresh tier) and that are
not in the Styles tab yet are downloaded (<= 720p), measured (lib/styles.measure: cuts, zoom,
shake, freeze, sudden sound hits, loud share, energy per second, ending type) + its song read
from YouTube's data (yt-dlp info), and their frame grids saved to Drive
`GTA6 Clipper/_styles/<date>/`; the video is deleted right after. Each run also refreshes the Sounds tab (songs
the studied Shorts use; the Renderer names one per clip) and the Hooks tab (hook texts of the top
Shorts from the Researcher's tags). Later pieces add speech, the Gemini style card, the
theirs-vs-ours gap list and comments.
Never fails the render run: any problem is printed and that Short skipped.

    python -m agents.style_learner     (env CLIPPER_STYLES = how many, default settings per_run; 0 = skip)
"""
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


def study(r, folder, js=None, now=None):
    """One Short -> Styles row. The video is always deleted."""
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


def main():
    settings = load_settings()
    cfg = settings.get("style_learner", {})
    n = int(os.environ.get("CLIPPER_STYLES", cfg.get("per_run", 30)) or 0)
    if n <= 0:
        print("Style Learner: skipped (CLIPPER_STYLES=0).")
        return 0
    out_root = os.environ.get("CLIPPER_OUTPUT_DIR", settings["render"]["output_dir"])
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
    picks = styles.pick_new(research, done, cfg.get("top_n", 100), n,
                            tuple(cfg.get("formats") or styles.STUDY_FORMATS))
    if not picks:
        print("Style Learner: no new top Shorts to study.")
        update_library(ss, research)
        return 0
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    folder = Path(out_root) / "_styles" / day
    js = os.environ.get("YTDLP_JS_RUNTIME")
    rows, ok = [], 0
    for i, r in enumerate(picks, 1):
        row, err = study(r, folder, js)
        rows.append(row)
        if row.get("status") == "studied":
            ok += 1
            song = f", song: {row['song']}" if row.get("song") else ""
            print(f"  {i:02d} {row['video_id']}: {row['duration_s']} s, {row['cuts_per_10s']} cuts/10s, "
                  f"zooms {row['zooms']}, shakes {row['shakes']}, freezes {row['freezes']}, sound hits {row['sound_hits']}, "
                  f"energy {row.get('energy_shape')}, ending {row.get('ending')}{song}")
        else:
            print(f"  {i:02d} {row['video_id']}: {row['status']}")
        if err and is_bot_block(err):
            print("  YouTube's bot check: stopping (restart the runtime and run again).")
            break
    try:
        sheets.upsert_rows(ws, TABS[TAB], "video_id", rows)
    except Exception as e:
        print(f"Style Learner: could not write the Styles tab ({str(e)[:120]}).")
    update_library(ss, research)
    print(f"Style Learner: studied {ok}/{len(picks)} new top Shorts -> Styles tab, grids in {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
