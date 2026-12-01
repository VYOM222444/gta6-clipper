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


def fmt_of(r):
    try:
        return (json.loads(r.get("features") or "{}") or {}).get("format") or ""
    except (ValueError, TypeError, AttributeError):
        return ""


def pick_new(research_rows, studied_ids, top_n=100, per_run=30):
    """The top `top_n` Shorts by views (one per video), minus the ones already studied,
    biggest first, at most `per_run`."""
    best = {}
    for r in research_rows:
        vid, url = str(r.get("video_id") or ""), r.get("url")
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
    if grid_dir:
        out["grids"] = " ".join(grids(path, grid_dir, vid, duration, payoff_time(rms)))
    return out
