"""Reference style 'ref8' (8 Dec 2026): the editing style measured with the reverse-video skill on the owner's 16
reference Shorts (Project doc claude/reference-teardown-2026-12-08.md). The owner approved all 21 rules and the 5
brand looks, and chose: every OLD editing skill OFF for this style, the overlapping rules rebuilt from the new
numbers, Gemini picks the graphics per clip.

What a ref8 clip gets (rule numbers from the teardown):
 1  split 50/50: facecam on top filling its half, gameplay below following the action; while the streamer is
    quiet (no words >= quiet_s) the gameplay goes full screen. No facecam: full-screen gameplay.
 2  cut pace: "framing cuts" every ~cut_every s on a word start: the framing jumps 100% <-> zoom_in (jump-cut
    look, nothing removed), so the clip has ~31 cuts/min like the references.
 3  captions: one word at a time, all caps, heavy condensed brand font, white with a black outline, ~4.7% of
    the height, centred on the seam (split) or at 62% (full screen).
 4  colour words: each phrase's strongest word in yellow, magenta or green (in turn).
 5  masked swears shown with their vowels dropped ("FCK").
 6  stage labels in the caption spot: *SHOCKED* (Gemini).
 7  the game's own subtitles stay (we never crop them out on purpose).
 8  "via @creator" credit (as before).
 9-11 red tint flash on reactions, white flash + whip blur on framing cuts (lib/flashes.py).
12  tilted sticker labels that pop in (0.17 s ease-out) and stay (Gemini).
13  red circle that follows the key thing (Gemini point + OpenCV template tracking), yellow arrow (Gemini).
14  big emoji on a fail (Gemini, from the brand's emoji set).
15  game-style info card for money / cheats / weapons (Gemini).
16  black title bar at the top with the hook (full-screen clips; neon glow on the neon brands).
17  facecam grid for multi-streamer clips: NOT built (our clips come from one stream).
18  countdown numbers for list clips (Gemini).
19  the camera never sits still: framing cuts + the follow crop.
20  loudness -14 LUFS (as before).
Every piece is optional: a missing Gemini plan, a failed track or a bad sticker never loses the clip.
"""
import json
import math
from pathlib import Path

W, H = 1080, 1920
SAFE_BOTTOM = 1920 - 300

BRANDS = {   # 8 Dec, owner approved: only graphics, fonts and emoji differ per brand
    "wasted_again": {"font": "Anton", "emoji": ["💀", "😵"], "glow": False},
    "neon_wanted": {"font": "Anton", "emoji": ["🚨", "😈"], "glow": True},
    "busted_again": {"font": "Anton", "emoji": ["🤡", "😭"], "glow": False},
    "neon_getaway": {"font": "Bebas Neue", "emoji": ["🏎️", "💨"], "glow": True},
    "five_star_chaos": {"font": "Anton", "emoji": ["🔥", "⭐"], "glow": False},
}
WORD_COLOURS = ["FFD60A", "FF2BD6", "39FF14"]   # teardown: yellow / magenta / green key words
VOWELS = set("AEIOU")


def look(brand):
    return BRANDS.get(brand, BRANDS["five_star_chaos"])


# --- Gemini editor (one call per clip) -------------------------------------------------------------

EDITOR_PROMPT = """You are the video editor of a viral GTA 6 Shorts channel. Watch this clip ({dur:.0f} s long).
Plan the graphics for it the way viral streamer-clip Shorts do: graphics are HEAVY, something new appears about
every 2 seconds, but never two at the same moment. All times are SECONDS FROM THE START OF THIS CLIP
(0 = first frame). x, y are fractions of the frame (0-1, from the top-left).
REQUIRED in every clip: at least 1 emoji, at least 1 circle or arrow on something real in the picture, and at
least 3 labels or stickers; about {n} graphics in total.
- labels: stage directions shown instead of the caption for 1-2 s, in CAPS between asterisks, 1-3 SHORT words,
  e.g. *SHOCKED*, *STEALS CAR*, *EVIL LAUGH*. Use them when something happens without words.
- stickers: short tilted labels on the gameplay that name the situation, 1-3 words, e.g. BAD ENDING,
  SAME ENDING, 5 STARS. dur 1.5-3 s.
- emoji: one big emoji on a fail, shock or funny moment. Choose ONLY from: {emoji}.
- circle: a red circle on the ONE small thing viewers must notice (a hat, a car, a cop, an animal), with its
  centre x, y at time `at` and how long to show it (1-2.5 s).
- arrow: an arrow pointing at a person or object, its tip at x, y.
- card: a game-style info card when money, a cheat, a weapon or a number matters, e.g. "$250,000",
  "CHEAT: INFINITE AMMO". dur 1.5-3 s.
- countdown: numbers 3, 2, 1 (or 1, 2, 3) only when the clip is a list of things.
- reactions: times of the 1-2 biggest reactions (scream, shock, laugh) for a red flash.
- source_captions_top: if the ORIGINAL video has its creator's own subtitles / caption bar burned in near the
  bottom (not the game's own UI or subtitles), the y fraction where that caption area starts (e.g. 0.78); else 0.
Return JSON only."""


def editor_schema():
    t = {"type": "NUMBER"}
    s = {"type": "STRING"}

    def arr(props, req):
        return {"type": "ARRAY", "items": {"type": "OBJECT", "properties": props, "required": req}}
    return {"type": "OBJECT", "properties": {
        "labels": arr({"at": t, "dur": t, "text": s}, ["at", "text"]),
        "stickers": arr({"at": t, "dur": t, "text": s}, ["at", "text"]),
        "emoji": arr({"at": t, "char": s}, ["at", "char"]),
        "circle": arr({"at": t, "dur": t, "x": t, "y": t}, ["at", "x", "y"]),
        "arrow": arr({"at": t, "x": t, "y": t}, ["at", "x", "y"]),
        "card": arr({"at": t, "dur": t, "text": s}, ["at", "text"]),
        "countdown": arr({"at": t, "n": t}, ["at", "n"]),
        "reactions": {"type": "ARRAY", "items": t},
        "source_captions_top": t,
    }}


def ask_editor(gem, row, dur, brand):
    """One Gemini call on the clip's YouTube window -> cleaned plan dict ({} when out of budget / failed)."""
    from lib.gemini import BudgetReached, GeminiError, video_parts
    if gem is None or gem.remaining() <= 0:
        return {}
    a = float(row.get("start_s") or 0)
    url = f"https://www.youtube.com/watch?v={row['video_id']}"
    prompt = EDITOR_PROMPT.format(dur=dur, emoji=" ".join(look(brand)["emoji"]), n=max(4, round(dur / 2)))
    try:
        plan, _ = gem.generate_json(video_parts(url, [(a, a + dur)]), prompt, editor_schema(), temperature=0.3)
    except BudgetReached:
        return {}
    except GeminiError as e:
        print(f"  note: editor plan failed ({str(e)[:100]})")
        return {}
    return clean_plan(plan if isinstance(plan, dict) else {}, dur, a, brand)


def clean_plan(p, dur, start=0.0, brand=None):
    """Clip-relative times (absolute answers moved back), inside the clip, sane lengths, limits."""
    def rel(t):
        try:
            t = float(t)
        except (TypeError, ValueError):
            return None
        if t > dur + 1 and start <= t <= start + dur + 1:   # Gemini answered in video time
            t -= start
        return t if 0.2 <= t <= dur - 0.4 else None

    def frac(v):
        try:
            return min(max(float(v), 0.0), 1.0)
        except (TypeError, ValueError):
            return None

    out = {}
    lim = {"labels": 4, "stickers": 4, "emoji": 3, "circle": 2, "arrow": 2, "card": 2, "countdown": 5}
    dflt = {"labels": 1.5, "stickers": 2.5, "emoji": 1.2, "circle": 1.8, "arrow": 1.4, "card": 2.2}
    allowed = look(brand)["emoji"] if brand else None
    for k, n in lim.items():
        items = []
        for it in (p.get(k) or []):
            if not isinstance(it, dict):
                continue
            t = rel(it.get("at"))
            if t is None:
                continue
            it = dict(it, at=round(t, 2))
            if k in dflt:
                d = it.get("dur")
                d = float(d) if isinstance(d, (int, float)) and 0.5 <= d <= 5 else dflt[k]
                it["dur"] = round(min(d, dur - t - 0.2), 2)
            if k in ("circle", "arrow"):
                it["x"], it["y"] = frac(it.get("x")), frac(it.get("y"))
                if it["x"] is None or it["y"] is None:
                    continue
            if "text" in it:
                it["text"] = str(it["text"]).strip().upper()
                if k in ("labels", "stickers"):   # round 1: '*CASH & CHECKING BALANCE LOS*' ran off screen
                    it["text"] = short_text(it["text"], 3)
                it["text"] = it["text"][:28]
                if not it["text"]:
                    continue
            if k == "emoji" and allowed and it.get("char") not in allowed:
                it["char"] = allowed[0]
            items.append(it)
        out[k] = sorted(items, key=lambda x: x["at"])[:n]
    out["reactions"] = sorted({round(t, 2) for t in (rel(x) for x in (p.get("reactions") or [])) if t})[:2]
    top = frac(p.get("source_captions_top"))
    out["source_captions_top"] = top if top and 0.55 <= top <= 0.95 else 0
    return out


def short_text(text, max_words=3):
    """Stage label / sticker text cut to whole words (asterisks kept)."""
    star = text.startswith("*")
    words = [w for w in text.strip("* ").split() if w not in ("&", "AND", "-")][:max_words]
    out = " ".join(words)
    return f"*{out}*" if star and out else out


def ensure_graphics(plan, dur, hits, brand):
    """'Full' graphics (owner, round 1): every clip gets at least one emoji. Gemini usually places it; if it
    did not (or no plan), put one on the biggest reaction / loud hit, else at ~60% of the clip."""
    plan = dict(plan or {})
    if plan.get("emoji"):
        return plan
    taken = [(g["at"], g["at"] + g.get("dur", 1.5)) for k in ("labels", "stickers", "card") for g in plan.get(k) or []]
    cands = [t for t in list(plan.get("reactions") or []) + list(hits or []) if 1.0 <= t <= dur - 1.4]
    cands.append(round(dur * 0.6, 2))
    for t in cands:
        if all(not (a - 0.3 <= t <= b + 0.3) for a, b in taken) or t == cands[-1]:
            plan["emoji"] = [{"at": round(t, 2), "dur": 1.2, "char": look(brand)["emoji"][0]}]
            break
    return plan


# --- words: captions, swears, framing cuts, quiet spans ----------------------------------------------

def fck(word):
    """Masked swear as the references show it: vowels dropped after the first letter ("FCK")."""
    w = "".join(c for c in word.upper() if c.isalnum() or c == "'")
    return (w[:1] + "".join(c for c in w[1:] if c not in VOWELS)) or w


def mask_swears(words, bad):
    """Whisper words -> same words with swears (rules.captions.mask_words, 'word*' = prefix) as FCK."""
    pats = [b.lower() for b in bad or []]

    def hit(w):
        x = "".join(c for c in w.lower() if c.isalpha())
        return any((x.startswith(p[:-1]) if p.endswith("*") else x == p) for p in pats if p)
    return [dict(w, word=fck(w["word"])) if hit(w["word"]) else w for w in words or []]


def framing_cuts(words, dur, every=1.9, first=0.3):
    """Cut times ~every s, snapped to the nearest word start (a cut on a word looks like a jump cut).
    -> [(t, pause_before)] (pause_before = silence before that word, used for the white flash)."""
    starts = [(w["start"], w["start"] - (words[i - 1]["end"] if i else 0.0)) for i, w in enumerate(words or [])]
    cuts, t = [], first
    while t < dur - 0.6:
        near = [s for s in starts if abs(s[0] - t) <= every * 0.4 and (not cuts or s[0] - cuts[-1][0] >= every * 0.6)]
        c = min(near, key=lambda s: abs(s[0] - t)) if near else (t, 0.0)
        if 0.25 <= c[0] <= dur - 0.6:
            cuts.append((round(c[0], 2), round(max(c[1], 0.0), 2)))
        t = (cuts[-1][0] if cuts else t) + every
    return cuts


def quiet_spans(words, dur, min_s=1.2, pad=0.15):
    """Spans with no speech >= min_s (the gameplay goes full screen there)."""
    spans, last = [], 0.0
    for w in words or []:
        if w["start"] - last >= min_s:
            spans.append((round(last + pad, 2), round(w["start"] - pad, 2)))
        last = max(last, w["end"])
    if dur - last >= min_s:
        spans.append((round(last + pad, 2), round(dur, 2)))
    return [(a, b) for a, b in spans if b - a >= 0.6]


def _between(spans):
    return "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in spans) or "0"


def zoom_spans(cuts, dur, avoid=()):
    """Framing alternates 100% / zoomed at each cut: the zoomed half of the spans (no zoom while a circle
    or arrow points at something, so the drawing stays on its target)."""
    pts = [0.0] + [c[0] for c in cuts] + [dur]
    spans = [(pts[i], pts[i + 1]) for i in range(1, len(pts) - 1, 2)]
    return [(a, b) for a, b in spans if all(b <= x or a >= y for x, y in avoid)]


# --- ASS: captions, stage labels, title / hook ---------------------------------------------------------

def _t(s):
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def _c(hex_rgb, alpha=0):
    h = hex_rgb.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _esc(text):
    return str(text).replace("\\", "").replace("{", "(").replace("}", ")")


def build_ass(words, labels, hook, credit, dur, brand, accent, split, seam_y, cfg=None, keyword_index=None,
              fonts_dir=None):
    """One-word captions on the seam / at 62%, colour words per phrase, stage labels in the caption spot,
    hook (split: above the seam for hook_s; full screen: black title bar at the top the whole clip)."""
    c = cfg or {}
    lk = look(brand)
    font = lk["font"]
    if fonts_dir and not (Path(fonts_dir) / (font.replace(" ", "") + ".ttf")).exists():
        font = "Anton"                                 # brand font not downloaded: never a fallback system font
    size = c.get("caption_size", 124)                 # cap height ~4.7% of 1920 (Anton caps ~0.72 x size)
    cap_y = seam_y if split else round(H * c.get("caption_y_full", 0.62))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,8,3,5,40,40,0,1
Style: Label,{font},{round(size * 0.82)},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,7,3,5,40,40,0,1
Style: Hook,{font},{c.get('hook_size', 96)},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,1,7,2,5,50,50,0,1
Style: Bar,{font},{c.get('bar_size', 86)},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,3,26,0,8,40,40,0,1
Style: Glow,{font},{c.get('bar_size', 86)},{_c(accent)},&H000000FF,{_c(accent)},&H00000000,0,0,0,0,100,100,1,0,1,10,0,8,40,40,0,1
Style: Credit,Poppins,36,&H40FFFFFF,&H000000FF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,2,0,4,60,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    lab_spans = [(l["at"], l["at"] + l.get("dur", 1.5)) for l in labels or []]
    lab_size = round(size * 0.82)
    for l in labels or []:
        txt = l["text"].strip("* ")
        fs = fit_size(f"*{txt}*", lab_size)
        fsz = f"\\fs{fs}" if fs != lab_size else ""
        lines.append(f"Dialogue: 2,{_t(l['at'])},{_t(min(dur, l['at'] + l.get('dur', 1.5)))},Label,,0,0,0,,"
                     f"{{\\pos({W // 2},{cap_y}){fsz}}}*{_esc(txt)}*")
    # phrases: sentence end / pause >= 0.45 s / 4 words; one coloured word each, colours in turn
    phrases, cur = [], []
    for i, w in enumerate(words or []):
        if cur and (len(cur) >= 4 or w["start"] - words[cur[-1]]["end"] >= 0.45
                    or str(words[cur[-1]]["word"]).rstrip()[-1:] in ".!?"):
            phrases.append(cur)
            cur = []
        cur.append(i)
    if cur:
        phrases.append(cur)
    kw = keyword_index or _strongest
    colour_of, n = {}, 0
    for ph in phrases:
        k = kw([words[i] for i in ph])
        if k is not None and len(ph) >= 2:
            colour_of[ph[k]] = WORD_COLOURS[n % len(WORD_COLOURS)]
            n += 1
    for i, w in enumerate(words or []):
        a = w["start"]
        b = words[i + 1]["start"] if i + 1 < len(words) and words[i + 1]["start"] - w["end"] < 0.45 else w["end"] + 0.12
        b = min(b, dur, a + c.get("caption_max_hold", 0.7))   # round 1: 'UTRA' sat 0.9 s+ (refs hold ~0.3 s)
        if b - a < 0.05 or any(x - 0.05 <= a < y for x, y in lab_spans):
            continue
        txt = _esc(str(w["word"]).strip().upper().strip(",.;:"))
        if not txt:
            continue
        col = f"\\c{_c(colour_of[i])}" if i in colour_of else ""
        lines.append(f"Dialogue: 0,{_t(a)},{_t(b)},Cap,,0,0,0,,{{\\pos({W // 2},{cap_y}){col}}}{txt}")
    if hook:
        text = _esc(str(hook).upper())
        if split:
            hs = c.get("hook_s", 2.5)
            lines.append(f"Dialogue: 3,{_t(0)},{_t(min(hs, dur))},Hook,,0,0,0,,"
                         f"{{\\pos({W // 2},{seam_y - c.get('hook_size', 96) - 30})}}{text}")
        else:
            y = c.get("bar_y", 120)
            if lk["glow"]:
                lines.append(f"Dialogue: 3,{_t(0)},{_t(dur)},Glow,,0,0,0,,{{\\pos({W // 2},{y})\\blur12}}{text}")
            lines.append(f"Dialogue: 4,{_t(0)},{_t(dur)},Bar,,0,0,0,,{{\\pos({W // 2},{y})}}{text}")
    if credit:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(dur)},Credit,,0,0,0,,{{\\pos(60,{SAFE_BOTTOM - 40})}}via {_esc(credit)}")
    return head + "\n".join(lines) + "\n"


def fit_size(text, size, max_w=W - 120, width_per_size=0.34):
    """Font size so the line fits the frame (Anton caps measured ~0.28-0.34 x size wide per letter)."""
    need = len(text) * size * width_per_size
    return size if need <= max_w else max(40, int(size * max_w / need))


def clean_end(words, dur, min_s=8.0, tail=0.35, min_cut=1.0):
    """Round 1 (owner): clips ended mid-word ('THE', 'WROTE') because the Watcher padded them to 15 s.
    -> new end: right after the last finished sentence (., !, ?) or, failing that, the last pause >= 0.5 s,
    that is >= min_s in; None when nothing better (cut < min_cut s or the speech runs to the end cleanly)."""
    if not words or dur <= min_s + min_cut:
        return None
    last = words[-1]
    if dur - last["end"] >= 0.6 and str(last["word"]).rstrip()[-1:] in ".!?":
        return None                       # already ends on a finished sentence with room after it
    done_at, pause_at = None, None
    for i, w in enumerate(words):
        end = w["end"] + tail
        if end < min_s or end > dur - min_cut:
            continue
        nxt = words[i + 1]["start"] if i + 1 < len(words) else dur
        cut = round(min(end, nxt - 0.05), 2)
        if str(w["word"]).rstrip()[-1:] in ".!?":
            done_at = cut                    # a finished sentence always wins
        elif i + 1 < len(words) and nxt - w["end"] >= 0.5:
            pause_at = cut                   # a pause BETWEEN words (never 'and then the' + silence)
    return done_at or pause_at


def _strongest(ws):
    """Index of the word to colour: numbers, then CAPS/long words, then '!' (None for filler phrases)."""
    best, score = None, 0
    for i, w in enumerate(ws):
        x = str(w["word"]).strip(" ,.?!;:")
        s = (3 if any(ch.isdigit() for ch in x) else 0) + (2 if len(x) >= 6 else 0) + \
            (1 if str(w["word"]).endswith("!") else 0) + (1 if x.isupper() and len(x) > 1 else 0)
        if s > score:
            best, score = i, s
    return best


# --- ffmpeg main pass ----------------------------------------------------------------------------------

def main_cmd(src, ass, fonts_dir, out, src_w, src_h, dur, has_audio, facecam=None, path=None, zooms=(),
             quiet=(), zoom_in=1.12, loudness=(-14, -1.5, 11), whips=(), whip_s=0.15, whip_px=36, crop_top=0):
    """split (facecam band = half) or full-screen follow crop; framing-cut zooms; quiet -> full gameplay;
    whip blur on the picture only; captions last (so text never blurs). crop_top: the source's own burned-in
    caption bar starts at this y fraction -> cut away. Basic filters only."""
    from lib.render import _follow_crop, _filter_path
    sub = f"ass='{_filter_path(ass)}':fontsdir='{_filter_path(fonts_dir)}'"
    if whips:
        half = whip_s / 2
        en = "+".join(f"between(t,{max(0, t - half):.2f},{t + half:.2f})" for t in whips)
        sub = f"avgblur=sizeX={whip_px}:sizeY=1:enable='{en}'," + sub
    head = "[0:v]fps=30"
    if crop_top and 0.5 <= crop_top < 1:
        keep = int(src_h * crop_top) // 2 * 2
        head += f",crop={src_w}:{keep}:0:0"
        if facecam:
            fx, fy, fw, fh = facecam
            facecam = (fx, fy * src_h / keep, fw, min(fh * src_h / keep, 1 - fy * src_h / keep))
        src_h = keep
    zexpr = _between(zooms)

    def zoomed(inp, outp, w, h, z):
        zw, zh = int(round(w * z / 2) * 2), int(round(h * z / 2) * 2)
        return (f"[{inp}]split=2[{inp}a][{inp}b];[{inp}b]scale={zw}:{zh},crop={w}:{h}[{inp}z];"
                f"[{inp}a][{inp}z]overlay=0:0:enable='{zexpr}'[{outp}]") if zooms else f"[{inp}]null[{outp}]"
    if facecam and src_w > src_h:
        fx, fy, fw, fh = facecam
        half = H // 2
        vf = (f"{head},split=3[c0][p0][f0];"
              f"[c0]crop=iw*{fw:.4f}:ih*{fh:.4f}:iw*{fx:.4f}:ih*{fy:.4f},"
              f"scale={W}:{half}:force_original_aspect_ratio=increase,crop={W}:{half},setsar=1[cam0];"
              + zoomed("cam0", "cam", W, half, zoom_in + 0.08) + ";"
              f"[p0]{_follow_crop(path, src_w, src_h, half, (fx, fw))},setsar=1[g0];"
              + zoomed("g0", "g", W, half, zoom_in) + ";"
              f"[cam][g]vstack=inputs=2,setsar=1[st];"
              f"[f0]{_follow_crop(path, src_w, src_h, H, (fx, fw))},setsar=1[full];"
              f"[st][full]overlay=0:0:enable='{_between(quiet)}'[mix];[mix]{sub}[v]")
    else:
        vf = (f"{head},{_follow_crop(path, src_w, src_h, H)},setsar=1[g0];"
              + zoomed("g0", "g", W, H, zoom_in) + f";[g]{sub}[v]")
    i, tp, lra = loudness
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-filter_complex", vf, "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", f"loudnorm=I={i}:TP={tp}:LRA={lra}", "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-t", f"{dur:.2f}", str(out)]
    return cmd


# --- graphics (Pillow PNGs + one overlay pass, reusing lib/stickers' overlay helpers) -------------------

def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _dark_text(accent):
    r, g, b = _hex(accent)
    return 0.299 * r + 0.587 * g + 0.114 * b > 150


def sticker_png(text, accent, fonts_dir, font_file, out, size=70, tilt=-4):
    """Tilted label box in the brand colour with a black outline (references: 'SAME ENDING', 'BAD ENDING')."""
    from PIL import Image, ImageDraw, ImageFont
    f = ImageFont.truetype(str(Path(fonts_dir) / font_file), size)
    tw = round(f.getlength(text))
    pad_x, pad_y = 30, 16
    w, h = tw + pad_x * 2, size + pad_y * 2
    img = Image.new("RGBA", (w + 16, h + 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, w + 8, h + 8), radius=14, fill=_hex(accent) + (255,), outline=(0, 0, 0, 255), width=6)
    fill = (0, 0, 0, 255) if _dark_text(accent) else (255, 255, 255, 255)
    d.text((8 + pad_x, 8 + pad_y - round(size * 0.1)), text, font=f, fill=fill)
    img = img.rotate(-tilt, expand=True, resample=Image.BICUBIC)
    img.crop(img.getbbox()).save(out)
    return out


def card_png(text, accent, fonts_dir, font_file, out, size=58):
    """Game-style info card: dark purple panel, brand-colour edge, white text (reference: '$250,000' card)."""
    from PIL import Image, ImageDraw, ImageFont
    f = ImageFont.truetype(str(Path(fonts_dir) / font_file), size)
    tw = round(f.getlength(text))
    w, h = max(tw + 70, 360), size + 50
    img = Image.new("RGBA", (w + 12, h + 12), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((6, 6, w + 6, h + 6), radius=12, fill=(34, 12, 64, 235), outline=_hex(accent) + (255,), width=5)
    d.text((6 + (w - tw) // 2, 6 + 25 - round(size * 0.12)), text, font=f, fill=(255, 255, 255, 255))
    img.save(out)
    return out


def circle_png(out, d=210, width=14, color="FF2020"):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((width // 2, width // 2, d - width // 2, d - width // 2),
                                outline=_hex(color) + (255,), width=width)
    img.save(out)
    return out


def number_png(n, fonts_dir, font_file, out, size=230):
    from PIL import Image, ImageDraw, ImageFont
    f = ImageFont.truetype(str(Path(fonts_dir) / font_file), size)
    img = Image.new("RGBA", (round(size * 1.1), round(size * 1.4)), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((14, 0), str(int(n)), font=f, fill=(255, 214, 10, 255), stroke_width=10,
                             stroke_fill=(0, 0, 0, 255))
    img.crop(img.getbbox()).save(out)
    return out


def track(src, t0, dur, x, y, fps=5, box=0.08, max_jump=0.12):
    """Follow the thing at (x, y) (fractions) from t0 for dur s with OpenCV template matching on the source.
    -> [(t, x, y)] (one point = the thing never moved / tracking failed: the circle stays put)."""
    try:
        import cv2
    except ImportError:
        return [(t0, x, y)]
    cap = cv2.VideoCapture(str(src))
    pts, tmpl = [], None
    try:
        for k in range(int(dur * fps) + 1):
            t = t0 + k / fps
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, fr = cap.read()
            if not ok:
                break
            g = cv2.cvtColor(cv2.resize(fr, (480, round(480 * fr.shape[0] / fr.shape[1]))), cv2.COLOR_BGR2GRAY)
            gh, gw = g.shape
            bw, bh = max(12, round(gw * box)), max(12, round(gw * box))
            if tmpl is None:
                cx, cy = round(x * gw), round(y * gh)
                x0, y0 = min(max(cx - bw // 2, 0), gw - bw), min(max(cy - bh // 2, 0), gh - bh)
                tmpl = g[y0:y0 + bh, x0:x0 + bw]
                pts.append((round(t, 2), x, y))
                continue
            px, py = pts[-1][1] * gw, pts[-1][2] * gh
            r = round(gw * max_jump) + bw
            sx0, sy0 = max(0, round(px - r)), max(0, round(py - r))
            area = g[sy0:min(gh, round(py + r)), sx0:min(gw, round(px + r))]
            if area.shape[0] < bh or area.shape[1] < bw:
                break
            res = cv2.matchTemplate(area, tmpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            if score < 0.6:          # lost it: the circle stays where it was last seen
                break
            nx, ny = (sx0 + loc[0] + bw / 2) / gw, (sy0 + loc[1] + bh / 2) / gh
            pts.append((round(t, 2), round(nx, 4), round(ny, 4)))
    finally:
        cap.release()
    return pts or [(t0, x, y)]


def lerp_expr(pts):
    """[(t, v)] -> flat ffmpeg expression of t, piecewise linear (no nested if; old-ffmpeg safe)."""
    if not pts:
        return "0"
    e = f"{pts[0][1]:.1f}"
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        if b > a and vb != va:
            e += f"+({(vb - va) / (b - a):.3f})*(min(max(t,{a:.2f}),{b:.2f})-{a:.2f})"
    return e


def graphics(plan, row, work, fonts_dir, accent, brand, src, src_w, src_h, split, path, quiet, dur, crop_top=0):
    """Gemini plan -> overlay items for lib/stickers.overlays (+ moving-circle items with x/y expressions).
    -> (items, tags)."""
    from PIL import Image
    from lib import stickers as stk
    work = Path(work)
    bid = row.get("batch_id", "clip")
    font_file = "BebasNeue.ttf" if look(brand)["font"] == "Bebas Neue" else "Anton.ttf"
    if not (Path(fonts_dir) / font_file).exists():
        font_file = "Anton.ttf"
    fg_h, top = (H // 2, H // 2) if split else (H, 0)
    ct = crop_top if crop_top and 0.5 <= crop_top < 1 else 1.0   # source caption bar cut away (main_cmd)
    if ct < 1:
        src_h = int(src_h * ct) // 2 * 2

    def mp(x, y, t):
        return None if y > ct else stk.map_point(x, y / ct, t, layout, src_w, src_h, fg_h, top, path)
    layout = "split" if split else "fill"
    items, tags = [], []

    def in_quiet(t):
        return split and any(a <= t <= b for a, b in quiet)

    def pop(png, cx, cy, t0, t1, key):
        pngs, xy = [], {}
        for i, (sc, a, b) in enumerate(stk.POP):
            p = png if sc == 1.0 else stk.scaled(png, sc, work / f"{bid}_{key}_{i}.png")
            sw, sh = Image.open(p).size
            xy[p] = (round(cx - sw / 2), round(cy - sh / 2))
            pngs.append((p, sc, a, b))
        items.append({"pngs": pngs, "xy": xy, "t0": t0, "t1": t1, "pop": True})

    for i, s in enumerate(plan.get("stickers") or []):
        try:
            png = sticker_png(s["text"], accent, fonts_dir, font_file, work / f"{bid}_st{i}.png")
            pop(png, W // 2, top + round(fg_h * 0.2), s["at"], s["at"] + s["dur"], f"st{i}")
            tags.append("sticker")
        except Exception as e:
            print(f"  note: sticker skipped ({str(e)[:80]})")
    for i, s in enumerate(plan.get("emoji") or []):
        try:
            png = stk.hook_emoji_png(s["char"], fonts_dir, work / f"{bid}_em{i}.png", size=300)
            if png:
                pop(png, W // 2, top + fg_h // 2, s["at"], s["at"] + s["dur"], f"em{i}")
                tags.append("emoji")
        except Exception as e:
            print(f"  note: emoji skipped ({str(e)[:80]})")
    for i, s in enumerate(plan.get("card") or []):
        try:
            png = card_png(s["text"], accent, fonts_dir, font_file, work / f"{bid}_cd{i}.png")
            pop(png, W // 2, top + round(fg_h * 0.76), s["at"], s["at"] + s["dur"], f"cd{i}")
            tags.append("card")
        except Exception as e:
            print(f"  note: card skipped ({str(e)[:80]})")
    cd = plan.get("countdown") or []
    for i, s in enumerate(cd):
        try:
            png = number_png(s["n"], fonts_dir, font_file, work / f"{bid}_n{i}.png")
            t1 = cd[i + 1]["at"] if i + 1 < len(cd) else dur
            pop(png, 150, top + 170, s["at"], t1, f"n{i}")
            tags.append("countdown")
        except Exception as e:
            print(f"  note: number skipped ({str(e)[:80]})")
    for i, s in enumerate(plan.get("arrow") or []):
        if in_quiet(s["at"]):
            continue
        pt = mp(s["x"], s["y"], s["at"])
        if pt is None:
            continue
        try:
            png = stk.arrow_png(work / f"{bid}_ar{i}.png", color="FFD60A")
            pw, ph = Image.open(png).size
            items.append({"png": png, "x": pt[0] - pw // 2, "y": max(10, pt[1] - ph - 10),
                          "t0": s["at"], "t1": s["at"] + s["dur"]})
            tags.append("arrow")
        except Exception as e:
            print(f"  note: arrow skipped ({str(e)[:80]})")
    for i, s in enumerate(plan.get("circle") or []):
        if in_quiet(s["at"]):
            continue
        try:
            pts = track(src, s["at"], s["dur"], s["x"], s["y"])
            canvas = [(t, mp(x, y, t)) for t, x, y in pts]
            canvas = [(t, p) for t, p in canvas if p]
            if not canvas:
                continue
            png = circle_png(work / f"{bid}_ci{i}.png")
            d = Image.open(png).size[0]
            xe = lerp_expr([(t, p[0] - d / 2) for t, p in canvas])
            ye = lerp_expr([(t, p[1] - d / 2) for t, p in canvas])
            items.append({"png": png, "x": f"'{xe}'", "y": f"'{ye}'", "t0": s["at"], "t1": s["at"] + s["dur"]})
            tags.append("circle" + ("trk" if len(canvas) > 1 else ""))
        except Exception as e:
            print(f"  note: circle skipped ({str(e)[:80]})")
    return items, sorted(set(tags))


# --- checker (style-short's loop: measure, compare with the references, fix the biggest gap) -------------

TARGETS = {"cuts_per_min": 31.4, "lufs": -14.3}   # streamer split clips, medians (measured 8 Dec)


def cut_interval(source_cuts_per_min, cfg=None):
    """Framing-cut interval so source cuts + framing cuts ~ the references' pace (31.4/min for stream clips)."""
    c = cfg or {}
    target = c.get("target_cuts_per_min", TARGETS["cuts_per_min"])
    need = target - (source_cuts_per_min or 0)
    if need < 8:            # the source already cuts fast (edited video): only a slow drift of framing
        return c.get("cut_every_max", 4.0)
    return round(min(max(60 / need, c.get("cut_every_min", 1.2)), c.get("cut_every_max", 4.0)), 2)


def check(measured_cuts_per_min, every, cfg=None):
    """Checker after a render: the cut finder can miss small framing jumps, so it only judges OVER-cutting
    (choppier than the references by > over_ratio) -> (new, longer interval or None, text)."""
    c = cfg or {}
    target = c.get("target_cuts_per_min", TARGETS["cuts_per_min"])
    if not measured_cuts_per_min:
        return None, "no cuts measured"
    if measured_cuts_per_min > target * c.get("over_ratio", 1.6) and every < c.get("cut_every_max", 4.0):
        return round(min(every * 1.5, c.get("cut_every_max", 4.0)), 2), \
            f"too choppy: {measured_cuts_per_min:.0f}/min vs references {target:.0f}"
    return None, f"cut pace {measured_cuts_per_min:.0f}/min (references {target:.0f}): ok"


def plan_json(plan):
    return json.dumps(plan, ensure_ascii=False)[:2000]
