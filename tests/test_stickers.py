import json

from agents import publish_batch, watcher
from lib import stickers as sx


def test_parse_and_hook_emoji():
    row = {"hook_emoji": "🤯 wow", "stickers": json.dumps([{"t": 5, "kind": "label", "text": "13 Years??"},
                                                           {"t": 6, "kind": "sparkles"}])}
    emo, items = sx.parse(row)
    assert emo == "🤯" and [i["kind"] for i in items] == ["label"]
    assert sx.parse({"stickers": "not json"}) == ("", [])


def test_map_time_through_dead_air_cut():
    keep = [(0.0, 2.0), (3.0, 6.0)]
    assert sx.map_time(1.5, keep) == 1.5
    assert sx.map_time(2.5, keep) is None          # this part was cut
    assert sx.map_time(4.0, keep) == 3.0
    assert sx.map_time(4.0, None) == 4.0


def test_plan_times_limits_and_no_overlap():
    items = [{"t": 1001.0, "kind": "label", "text": "a"}, {"t": 1001.5, "kind": "question"},
             {"t": 1004.0, "kind": "arrow"}, {"t": 1000.1, "kind": "label", "text": "too early"},
             {"t": 1009.9, "kind": "label", "text": "too late"}, {"t": 1007.0, "kind": "question"},
             {"t": 1008.0, "kind": "label", "text": "4th"}]
    p = sx.plan(items, 1000, 10.0)
    assert [(s["kind"], s["t0"]) for s in p] == [("label", 1.0), ("arrow", 4.0), ("question", 7.0)]
    assert p[0]["t1"] == 2.6


def test_map_point_blur_and_fill():
    # blur: the whole 16:9 frame is shown in a band
    assert sx.map_point(0.5, 0.5, 0, "blur", 1920, 1080, 608, 656) == (540, 960)
    # fill without a path: centre crop of the 16:9 frame -> the far left is cropped away
    assert sx.map_point(0.05, 0.5, 0, "fill", 1920, 1080) is None
    assert sx.map_point(0.5, 0.5, 0, "fill", 1920, 1080) == (540, 960)
    # following the action to the right: a thing on the right is now on screen
    assert sx.map_point(0.85, 0.5, 2.0, "fill", 1920, 1080, path=[(0.0, 0.5), (1.0, 0.8)]) is not None


def test_place_keeps_on_screen():
    x, y = sx.place("arrow", (150, 180), (540, 900))
    assert x == 465 and y == 900 - 180 - 10
    x, y = sx.place("label", (500, 120), (1000, 300))
    assert 30 <= x <= sx.W - 530 and y >= 140
    assert sx.place("question", (200, 300), None)[1] > 0


def test_overlay_cmd():
    items = [{"png": "/a.png", "x": 10, "y": 20, "t0": 1.0, "t1": 2.0, "pop": False},
             {"pngs": [("/b0.png", 0.72, 0.0, 0.09), ("/b.png", 1.0, 0.09, None)],
              "xy": {"/b0.png": (5, 5), "/b.png": (0, 0)}, "t0": 3.0, "t1": 4.5, "pop": True}]
    c = sx.cmd("in.mp4", "out.mp4", items)
    g = c[c.index("-filter_complex") + 1]
    assert c.count("-loop") == 3 and "[0:v][1:v]overlay=x=10:y=20" in g
    assert "between(t,3.00,3.09)" in g and "between(t,3.09,4.50)" in g and "-c:a" in c
    assert sx.cmd("in", "out", []) is None


def test_label_png_draws(tmp_path):
    import shutil
    from pathlib import Path
    fonts = Path("/usr/share/fonts/truetype")
    anton = next(fonts.rglob("Anton-Regular.ttf"), None)
    emoji = next(fonts.rglob("NotoColorEmoji.ttf"), None)
    if not (anton and emoji):
        import pytest
        pytest.skip("fonts not installed")
    shutil.copy(anton, tmp_path / "Anton.ttf")
    shutil.copy(emoji, tmp_path / "NotoColorEmoji.ttf")
    from PIL import Image
    out = sx.label_png("Zameen ke Andar 😭", "FF2BD6", tmp_path, tmp_path / "l.png")
    img = Image.open(out)
    assert img.width > 300 and img.mode == "RGBA"
    assert sx.hook_emoji_png("🤯", tmp_path, tmp_path / "e.png", 96)


def test_watcher_stickers_json_absolute_and_inside():
    m = {"segment": 1, "stickers": [{"at": 5, "kind": "label", "text": "Glitch Machine", "x": 0.3, "y": 1.4},
                                    {"at": 40, "kind": "arrow"}, {"at": 6, "kind": "label", "text": ""},
                                    {"at": 7, "kind": "question"}]}
    windows = [(0, 30), (100, 160)]
    got = json.loads(watcher.stickers_json(m, windows, 100, 130))
    assert got == [{"t": 105.0, "kind": "label", "text": "Glitch Machine", "x": 0.3, "y": 1.0},
                   {"t": 107.0, "kind": "question", "text": "", "x": 0.5, "y": 0.5}]
    assert watcher.stickers_json({"stickers": []}, windows, 0, 10) == ""


def test_publish_batch_copies_stickers(monkeypatch):
    m = {"moment_id": "m1", "video_id": "v", "start_s": 10, "end_s": 30, "hook_emoji": "😭", "logo": "vi",
         "stickers": '[{"t": 12, "kind": "question"}]'}
    monkeypatch.setattr(publish_batch, "validate", lambda *a, **k: [])
    batch = {"batch_id": "2026-12-03", "clips": [{"moment_id": "m1", "brand": "wasted_again", "content_type": "chaos",
             "hook_text": "h", "title_label": "L", "title": "t", "description": "d", "hashtags": "#GTA6",
             "creator_credit": "@c", "ig_caption": "x"}]}
    good, bad = publish_batch.build_rows(batch, {"m1": m}, [], {"batch": {}}, {})
    assert good[0]["stickers"] == '[{"t": 12, "kind": "question"}]' and good[0]["hook_emoji"] == "😭"
    assert good[0]["logo"] == "vi"


def test_logo_file_follows_watcher_pick():
    from agents import render_batch
    cfg = {"output_dir": "/d"}
    assert str(render_batch.logo_file(cfg, {"logo": "full"})) == "/d/assets/gta6_logo.png"
    assert str(render_batch.logo_file(cfg, {"logo": "VI"})) == "/d/assets/gta6_logo_vi.png"
    assert render_batch.logo_file(cfg, {"logo": "none"}) is None and render_batch.logo_file(cfg, {}) is None


def test_vary_emoji_max_two_of_the_same():
    rows = [{"batch_id": f"2026-12-03-{i:02d}", "hook_emoji": "\U0001F480"} for i in range(1, 6)] + \
           [{"batch_id": "2026-12-03-06", "hook_emoji": ""}, {"batch_id": "2026-12-03-07", "hook_emoji": "\U0001F602"}]
    assert sx.vary_emoji(rows) == 3
    emos = [r["hook_emoji"] for r in rows]
    assert emos[:2] == ["\U0001F480"] * 2 and emos[5] == ""
    assert max(emos.count(e) for e in set(emos) if e) <= 2
