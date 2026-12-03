"""Sticker pop-ups (skill 'stickers', OFF until the owner tests it).

Owner's choices (2 Dec), from 7 top GTA 6 Shorts the Style Learner flagged for emoji/stickers
(checked by Claude on their frame grids: the GTA VI logo popping in 4/7, label pills with emoji,
emoji at the end of the top text, a red arrow at a door, a "?" sticker; no free-flying emoji):
  - label pill: bold white text on a rounded box in the brand's accent colour, may end with one emoji
  - "?": a big yellow question mark
  - arrow: red arrow pointing at the thing to notice
  - hook emoji: one emoji at the end of the hook text
  - logo: the real GTA VI logo (owner uploads Drive `GTA6 Clipper/assets/gta6_logo.png`) popping in
    at the start for ~2 s; skipped while the file isn't there
Where and when: the Watcher's Gemini call (it sees the video) returns `stickers` [{t, kind, text, x, y}]
in seconds of the original video + `hook_emoji`; max 3 + the logo. Images are drawn with Pillow (colour
emoji from Noto Color Emoji, free), shown with ffmpeg overlay (basic filters, Colab's ffmpeg 4.4) and
popped in with 3 sizes (72% -> 108% -> 100%) like the captions.
"""
import json
import re
from pathlib import Path

W, H = 1080, 1920
POP = ((0.72, 0.0, 0.09), (1.08, 0.09, 0.16), (1.0, 0.16, None))   # (scale, from, to) after the pop-in
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]+")
EMOJI_FONT = "NotoColorEmoji.ttf"
SHOW = {"label": 1.6, "question": 1.2, "arrow": 1.4}


def parse(row):
    """Batch row -> (hook_emoji, [stickers]) (bad JSON -> nothing)."""
    try:
        items = json.loads(row.get("stickers") or "[]")
    except (ValueError, TypeError):
        items = []
    items = [s for s in items if isinstance(s, dict) and s.get("kind") in SHOW]
    emo = EMOJI_RE.findall(str(row.get("hook_emoji") or ""))
    return (emo[0] if emo else ""), items


def map_time(t, keep):
    """Time in the source clip -> time after the dead-air cut (keep = [(a, b)] kept spans), None if cut."""
    if not keep:
        return t
    done = 0.0
    for a, b in keep:
        if a <= t <= b:
            return round(done + t - a, 2)
        done += b - a
    return None


def plan(items, clip_start, duration, keep=None, limit=3, lead=0.3, tail=0.6):
    """Stickers -> [{kind, text, x, y, t0, t1}] in clip seconds, inside the clip, not overlapping."""
    out, busy_until = [], -1.0
    for s in sorted(items, key=lambda s: float(s.get("t", 0))):
        t = map_time(float(s.get("t", 0)) - float(clip_start or 0), keep)
        if t is None or t < lead or t > duration - tail or t < busy_until:
            continue
        t1 = min(t + SHOW[s["kind"]], duration - 0.1)
        out.append({"kind": s["kind"], "text": str(s.get("text") or ""), "x": float(s.get("x", 0.5)),
                    "y": float(s.get("y", 0.5)), "t0": round(t, 2), "t1": round(t1, 2)})
        busy_until = t1
        if len(out) >= limit:
            break
    return out


def map_point(x, y, t, layout, src_w, src_h, fg_h=H, top=0, path=None):
    """A point on the source frame (fractions) -> canvas pixels, or None when it's cropped away."""
    if layout in ("fill", "split") and src_w > src_h:
        scale = fg_h / src_h
        sw = src_w * scale
        cx = 0.5
        for pt, px in path or []:
            if pt > t:
                break
            cx = px
        left = min(max(cx * sw - W / 2, 0), sw - W)
        px, py = x * sw - left, top + y * fg_h
    else:
        px, py = x * W, top + y * fg_h
    if not (40 <= px <= W - 40 and top + 20 <= py <= top + fg_h - 20):
        return None
    return round(px), round(py)


# --- images (Pillow) -----------------------------------------------------------------------------

def _font(fonts_dir, name, size):
    from PIL import ImageFont
    return ImageFont.truetype(str(Path(fonts_dir) / name), size)


def _emoji_img(ch, fonts_dir, size):
    """One colour emoji as an RGBA image `size` px tall (Noto Color Emoji draws at 109 px)."""
    from PIL import Image, ImageDraw
    f = _font(fonts_dir, EMOJI_FONT, 109)
    img = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((8, 8), ch, font=f, embedded_color=True)
    box = img.getbbox()
    if not box:
        return None
    img = img.crop(box)
    return img.resize((max(1, round(img.width * size / img.height)), size))


def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def label_png(text, accent, fonts_dir, out, size=64):
    from PIL import Image, ImageDraw
    emo = EMOJI_RE.findall(text)
    words = EMOJI_RE.sub("", text).strip()
    f = _font(fonts_dir, "Anton.ttf", size)
    tw = round(f.getlength(words)) if words else 0
    e = _emoji_img(emo[0], fonts_dir, round(size * 0.95)) if emo else None
    pad_x, pad_y, gap = 34, 18, 14
    w = pad_x * 2 + tw + ((gap + e.width) if e else 0)
    h = size + pad_y * 2 + 6
    img = Image.new("RGBA", (w + 12, h + 12), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((6, 10, w + 6, h + 10), radius=h // 2, fill=(0, 0, 0, 110))        # shadow
    d.rounded_rectangle((4, 4, w + 4, h + 4), radius=h // 2, fill=_hex(accent) + (255,))
    if words:
        d.text((4 + pad_x, 4 + pad_y - round(size * 0.08)), words, font=f, fill=(255, 255, 255, 255),
               stroke_width=2, stroke_fill=(0, 0, 0, 160))
    if e:
        img.alpha_composite(e, (4 + pad_x + tw + (gap if words else 0), 4 + (h - e.height) // 2))
    img.save(out)
    return out


def question_png(fonts_dir, out, size=300):
    from PIL import Image, ImageDraw
    f = _font(fonts_dir, "Anton.ttf", size)
    img = Image.new("RGBA", (round(size * 0.75), round(size * 1.3)), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((20, 0), "?", font=f, fill=(255, 214, 10, 255), stroke_width=12,
                             stroke_fill=(0, 0, 0, 255))
    img.crop(img.getbbox()).save(out)
    return out


def arrow_png(out, size=170, color="FF2D2D"):
    """A thick arrow pointing DOWN; its tip is the bottom-centre of the image."""
    from PIL import Image, ImageDraw
    w, h = round(size * 0.8), size
    img = Image.new("RGBA", (w + 20, h + 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, sh = w // 2 + 10, round(w * 0.22)
    pts = [(cx - sh, 10), (cx + sh, 10), (cx + sh, round(h * 0.5)), (w + 6, round(h * 0.5)),
           (cx, h + 8), (14, round(h * 0.5)), (cx - sh, round(h * 0.5))]
    d.polygon(pts, fill=_hex(color) + (255,), outline=(255, 255, 255, 255), width=8)
    img.save(out)
    return out


def scaled(png, scale, out):
    from PIL import Image
    img = Image.open(png)
    img.resize((max(2, round(img.width * scale)), max(2, round(img.height * scale)))).save(out)
    return out


def hook_emoji_png(ch, fonts_dir, out, size=96):
    e = _emoji_img(ch, fonts_dir, size)
    if e is None:
        return None
    e.save(out)
    return out


def text_width(text, fonts_dir, size, font="Anton.ttf"):
    """Width of `text` as libass draws it at \\fs`size` (libass makes ascent + descent = size; Pillow
    uses the em size, so its width is scaled down by size / (ascent + descent))."""
    try:
        f = _font(fonts_dir, font, size)
        a, d = f.getmetrics()
        return f.getlength(text) * size / max(1, a + d) * 0.92
    except OSError:
        return len(text) * size * 0.32


# --- ffmpeg ---------------------------------------------------------------------------------------

def place(kind, png_size, point):
    """Top-left corner for a sticker: arrow tip on the point (from above), '?' beside it, label above it."""
    pw, ph = png_size
    if point is None:   # thing not on screen (or no position): a safe spot in the upper middle
        point = (W // 2, round(H * 0.42))
    x, y = point
    if kind == "arrow":
        return x - pw // 2, max(10, y - ph - 10)
    if kind == "question":
        return min(W - pw - 30, x + 60) if x < W * 0.6 else max(30, x - pw - 60), max(30, y - ph // 2)
    return min(max(30, x - pw // 2), W - pw - 30), max(140, y - ph - 70)


def overlays(items):
    """items: [{"png": path, "x": int, "y": int, "t0": s, "t1": s, "pop": bool}] ->
    (extra ffmpeg inputs, filter_complex) for one pass over the finished clip ([0:v])."""
    inputs, chain, last, n = [], [], "0:v", 0
    for it in items:
        frames = it["pngs"] if it.get("pop") else [(it["png"], 1.0, 0.0, None)]
        for png, _, a, b in frames:
            inputs += ["-loop", "1", "-i", str(png)]
            n += 1
            t0 = it["t0"] + a
            t1 = it["t1"] if b is None else min(it["t1"], it["t0"] + b)
            x, y = it["xy"][png] if isinstance(it.get("xy"), dict) else (it["x"], it["y"])
            out = f"s{n}"
            chain.append(f"[{last}][{n}:v]overlay=x={x}:y={y}:shortest=1:"
                         f"enable='between(t,{t0:.2f},{t1:.2f})'[{out}]")
            last = out
    return inputs, ";".join(chain), last


def cmd(src, dst, items):
    inputs, graph, last = overlays(items)
    if not graph:
        return None
    return (["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)] + inputs +
            ["-filter_complex", graph, "-map", f"[{last}]", "-map", "0:a?", "-c:v", "libx264",
             "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "copy", str(dst)])


def build(row, work, fonts_dir, accent, duration, clip_start, layout, src_w, src_h, fg_h, top,
          path=None, keep=None, hook_xy=None, hook_t=(0.0, 2.5), hook_size=96, logo=None, limit=3):
    """All sticker overlays for one clip -> (items for cmd, tags). Never raises on a single bad sticker."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    bid = row.get("batch_id", "clip")
    emo, raw = parse(row)
    items, tags = [], []

    def popped(png, x, y, t0, t1, key):
        from PIL import Image
        pngs, xy = [], {}
        bw, bh = Image.open(png).size
        cx, cy = x + bw / 2, y + bh / 2
        for i, (sc, a, b) in enumerate(POP):
            p = png if sc == 1.0 else scaled(png, sc, work / f"{bid}_{key}_{i}.png")
            sw, sh = Image.open(p).size
            xy[p] = (round(cx - sw / 2), round(cy - sh / 2))
            pngs.append((p, sc, a, b))
        items.append({"pngs": pngs, "xy": xy, "t0": t0, "t1": t1, "pop": True})

    for i, s in enumerate(plan(raw, clip_start, duration, keep, limit)):
        try:
            if s["kind"] == "label":
                png = label_png(s["text"], accent, fonts_dir, work / f"{bid}_lab{i}.png")
            elif s["kind"] == "question":
                png = question_png(fonts_dir, work / f"{bid}_q{i}.png")
            else:
                png = arrow_png(work / f"{bid}_arr{i}.png")
            from PIL import Image
            size = Image.open(png).size
            pt = map_point(s["x"], s["y"], s["t0"], layout, src_w, src_h, fg_h, top, path)
            if s["kind"] == "arrow" and pt is None:
                continue        # the thing it points at is cropped away
            x, y = place(s["kind"], size, pt)
            popped(png, x, y, s["t0"], s["t1"], f"s{i}")
            tags.append(s["kind"])
        except Exception as e:   # one bad sticker never stops the clip
            print(f"  note: sticker skipped ({str(e)[:80]})")
    if emo and hook_xy:
        try:
            png = hook_emoji_png(emo, fonts_dir, work / f"{bid}_hemo.png", hook_size)
            if png:
                from PIL import Image
                ew, eh = Image.open(png).size
                items.append({"png": png, "x": round(hook_xy[0]), "y": round(hook_xy[1] - eh / 2),
                              "t0": hook_t[0], "t1": hook_t[1], "pop": False})
                tags.append("hookemoji")
        except Exception as e:
            print(f"  note: hook emoji skipped ({str(e)[:80]})")
    if logo and Path(logo).exists():
        try:
            from PIL import Image
            img = Image.open(logo).convert("RGBA")
            lw = 340
            img = img.resize((lw, max(2, round(img.height * lw / img.width))))
            png = work / f"{bid}_logo.png"
            img.save(png)
            ly = max(60, round((hook_xy[1] if hook_xy else 330) - img.height - 90))
            popped(png, (W - lw) // 2, ly, 0.2, min(2.2, duration - 0.2), "logo")
            tags.append("logo")
        except Exception as e:
            print(f"  note: logo skipped ({str(e)[:80]})")
    return items, tags


EMOJI_POOL = ("\U0001F602", "\U0001F62D", "\U0001F92F", "\U0001F631", "\U0001F525", "\U0001F62E", "\U0001F480")


def vary_emoji(rows, max_same=2):
    """Owner (3 Dec): the Watcher put \U0001F480 on 9 of 14 hooks. Within one batch the same hook emoji is kept on
    at most `max_same` clips (in batch order); later repeats get the least-used emoji of EMOJI_POOL.
    Changes the rows in place, returns how many were swapped."""
    count, swapped = {}, 0
    for r in sorted(rows, key=lambda r: str(r.get("batch_id"))):
        emo, _ = parse(r)
        if not emo:
            continue
        if count.get(emo, 0) >= max_same:
            emo = min(EMOJI_POOL, key=lambda e: (count.get(e, 0), EMOJI_POOL.index(e)))
            r["hook_emoji"] = emo
            swapped += 1
        count[emo] = count.get(emo, 0) + 1
    return swapped
