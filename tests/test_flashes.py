from lib import flashes, render


def test_cut_times_from_keep_spans():
    keep = [(0.0, 2.0), (2.5, 4.0), (5.2, 9.0)]
    assert flashes.cut_times(keep) == [(2.0, 0.5), (3.5, 1.2)]
    assert flashes.cut_times(None) == []


def test_plan_red_white_whip():
    cuts = [(1.0, 0.4), (2.5, 1.2), (4.0, 0.5), (4.6, 0.3), (7.0, 0.4)]
    p = flashes.plan([0.6, 3.0, 5.5, 8.2, 9.0], 9.0, cuts, 10.0)
    assert p["red"] == [3.0]                  # 0.6 too early, 8.2/9.0 near the payoff, 5.5 < 3 s after 3.0
    assert p["white"] == [2.5]                # the cut that removed the longest gap
    assert p["whip"] == [1.0, 4.0, 7.0]       # 4.6 too close to 4.0
    assert flashes.tags(p) == ["red1", "white", "whip3"]


def test_plan_nothing_and_cmd_none():
    p = flashes.plan([], None, [], 10.0)
    assert p == {"red": [], "white": [], "whip": []}
    assert flashes.cmd("a.mp4", "b.mp4", p, 1080, 1920, 10.0) is None


def test_cmd_has_basic_filters_only():
    p = {"red": [3.0], "white": [5.0], "whip": [7.0]}
    c = flashes.cmd("a.mp4", "b.mp4", p, 1080, 1920, 10.0)
    fc = c[c.index("-filter_complex") + 1]
    assert "colorchannelmixer" in fc and "fade=t=in" in fc and "avgblur" in fc
    assert "enable='between(t,3.00" in fc and "-c:a" in c


def test_split_band_half_and_seam_captions():
    assert render.split_cam_h((0.0, 0.0, 0.3, 0.3), 1920, 1080, band=0.5) == 960
    tpl = render.load_template("busted_again")
    tpl.update({"layout": "split", "split_cam_h": 960, "split_band": 0.5})
    chunks = render.chunk_words([{"word": "go", "start": 0.0, "end": 0.5}], 1)
    ass = render.build_ass(tpl, chunks, "", "Hook here", "", 5.0,
                           1920, 1080, {"captions": "word_by_word", "hook_text": True, "title_label": False})
    cap = next(l for l in ass.splitlines() if l.startswith("Dialogue: 0,"))
    assert "\\pos(540,960)" in cap
    hook = next(l for l in ass.splitlines() if "HOOK HERE" in l)
    assert "\\pos(540,960)" not in hook
