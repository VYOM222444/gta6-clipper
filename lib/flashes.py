"""Skill 'flashes' (8 Dec reference teardown, rules 9-11, owner approved):
- red tint flash on big loud reactions (fades in ~0.13 s, gone by ~0.55 s; clips 09 and 13),
- white flash over one jump cut (~0.3 s, brightest in the middle; clip 10),
- whip blur (horizontal motion blur, ~0.15 s) on the other jump cuts (clip 09).
Times are seconds in the rendered clip. Cut points come from the dead-air keep spans, so with no
dead-air cut there are no whips / white flash, only red flashes on the hits.
One ffmpeg pass on the finished clip, basic filters only (Colab's ffmpeg 4.4)."""

RED = "0xFF1E1E"
WHITE = "0xFFFFFF"


def cut_times(keep):
    """Jump-cut times in the cut clip from dead-air keep spans [(a, b), ...] of the source, with the
    length of the gap each cut removed: [(t, gap_s)]."""
    out, t = [], 0.0
    for i, (a, b) in enumerate(keep or []):
        if i:
            out.append((round(t, 2), round(a - keep[i - 1][1], 2)))
        t += b - a
    return out


def plan(hits, payoff, cuts, end, cfg=None):
    """-> {"red": [t], "white": [t], "whip": [t]}.
    red: loud hits (not within 1 s of the payoff, which already gets the freeze punch's white flash),
    >= 1 s in, >= 0.8 s before the end, >= red_gap apart, max red_max.
    white: the cut that removed the longest gap (>= white_min_gap s), after the first 2 s.
    whip: the other cuts, >= whip_gap apart and >= 0.5 s from any flash, max whip_max."""
    c = cfg or {}
    taken = []

    def free(t, gap):
        return all(abs(t - x) >= gap for x in taken)

    red = []
    for t in sorted(hits or []):
        if t < 1.0 or t > end - 0.8 or (payoff is not None and abs(t - payoff) < 1.0):
            continue
        if free(t, c.get("red_gap", 3.0)) and len(red) < c.get("red_max", 2):
            red.append(round(t, 2))
            taken.append(t)
    inside = [(t, g) for t, g in (cuts or []) if 0.3 <= t <= end - 0.5]
    white = []
    big = [x for x in inside if x[0] >= 2.0 and x[1] >= c.get("white_min_gap", 0.8)]
    if big:
        t = max(big, key=lambda x: x[1])[0]
        if free(t, 0.5):
            white.append(t)
            taken.append(t)
    whip = []
    for t, _ in inside:
        if len(whip) >= c.get("whip_max", 4):
            break
        if free(t, 0.5) and all(abs(t - w) >= c.get("whip_gap", 1.5) for w in whip):
            whip.append(t)
            taken.append(t)
    return {"red": red, "white": white, "whip": sorted(whip)}


def cmd(src, dst, p, w, h, end, has_audio=True, cfg=None):
    """ffmpeg command for the flashes plan, or None when there is nothing to do."""
    c = cfg or {}
    if not (p["red"] or p["white"] or p["whip"]):
        return None
    dur = f"{end + 1:.2f}"
    inputs, chain, last, n = [], [], "0:v", 1
    for kind, times in (("red", p["red"]), ("white", p["white"])):
        col = RED if kind == "red" else WHITE
        alpha = c.get("red_alpha", 0.45) if kind == "red" else c.get("white_alpha", 0.9)
        fin = c.get("red_in", 0.13) if kind == "red" else c.get("white_in", 0.12)
        fout = c.get("red_out", 0.42) if kind == "red" else c.get("white_out", 0.18)
        for t in times:
            a = max(0.0, t - (0 if kind == "red" else fin))   # white peaks ON the cut
            inputs += ["-f", "lavfi", "-i", f"color=c={col}:s={w}x{h}:r=30:d={dur}"]
            chain.append(f"[{n}:v]format=rgba,colorchannelmixer=aa={alpha},"
                         f"fade=t=in:st={a:.2f}:d={fin}:alpha=1,"
                         f"fade=t=out:st={a + fin:.2f}:d={fout}:alpha=1[f{n}];"
                         f"[{last}][f{n}]overlay=0:0:enable='between(t,{a:.2f},{a + fin + fout:.2f})'[v{n}]")
            last, n = f"v{n}", n + 1
    if p["whip"]:
        half = c.get("whip_seconds", 0.15) / 2
        en = "+".join(f"between(t,{max(0, t - half):.2f},{t + half:.2f})" for t in p["whip"])
        chain.append(f"[{last}]avgblur=sizeX={c.get('whip_px', 36)}:sizeY=1:enable='{en}'[vw]")
        last = "vw"
    fc = ";".join(chain)
    out = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)] + inputs + \
          ["-filter_complex", fc, "-map", f"[{last}]"]
    if has_audio:
        out += ["-map", "0:a:0", "-c:a", "copy"]
    out += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-t", f"{end:.2f}", str(dst)]
    return out


def tags(p):
    t = []
    if p["red"]:
        t.append(f"red{len(p['red'])}")
    if p["white"]:
        t.append("white")
    if p["whip"]:
        t.append(f"whip{len(p['whip'])}")
    return t
