from lib import newstyle as ns


def W(word, a, b):
    return {"word": word, "start": a, "end": b}


def test_fck_and_mask():
    assert ns.fck("fucking") == "FCKNG" and ns.fck("shit") == "SHT"
    out = ns.mask_swears([W("what", 0, 0.2), W("fucking", 0.3, 0.6)], ["fuck*"])
    assert [w["word"] for w in out] == ["what", "FCKNG"]


def test_clean_plan_times_limits_and_emoji():
    raw = {"labels": [{"at": 95.0, "text": "*shocked*"}], "stickers": [{"at": 1.0, "dur": 9, "text": "same ending"}],
           "emoji": [{"at": 3, "char": "🍕"}], "circle": [{"at": 2, "x": 1.4, "y": 0.5}, {"at": 2, "x": "a", "y": 1}],
           "card": [{"at": 30, "text": "$1"}], "reactions": [2.0, 4.0, 6.0]}
    p = ns.clean_plan(raw, 12.0, start=90.0, brand="wasted_again")
    assert p["labels"] == [{"at": 5.0, "text": "*SHOCKED*", "dur": 1.5}]   # video time 95 -> clip time 5
    assert p["stickers"][0]["dur"] == 2.5 and p["stickers"][0]["text"] == "SAME ENDING"
    assert p["emoji"][0]["char"] == "💀"                                   # not in the brand's set
    assert len(p["circle"]) == 1 and p["circle"][0]["x"] == 1.0
    assert p["card"] == [] and p["reactions"] == [2.0, 4.0]


def test_framing_cuts_snap_to_words_and_zoom_spans():
    words = [W("a", 0.5, 0.7), W("b", 1.1, 1.3), W("c", 3.0, 3.2), W("d", 4.8, 5.0), W("e", 7.0, 7.2)]
    cuts = ns.framing_cuts(words, 9.0, every=2.0, first=1.0)
    assert [c[0] for c in cuts][:3] == [1.1, 3.0, 4.8]
    assert ns.framing_cuts(words, 9.0, every=2.0)[0][0] == 0.5    # round 1: first cut early (refs 0.23 s)
    assert cuts[1][1] == 1.7                       # silence before "c"
    spans = ns.zoom_spans(cuts, 9.0)
    assert spans[0] == (1.1, 3.0)
    assert ns.zoom_spans(cuts, 9.0, avoid=[(1.5, 2.0)])[0] != (1.1, 3.0)


def test_quiet_spans():
    words = [W("a", 0.2, 0.5), W("b", 3.0, 3.3)]
    assert ns.quiet_spans(words, 6.0) == [(0.65, 2.85), (3.45, 6.0)]


def test_build_ass_seam_colours_labels_bar():
    words = [W("no", 0.0, 0.2), W("way", 0.25, 0.4), W("250000", 0.45, 0.8), W("bro", 2.0, 2.2)]
    ass = ns.build_ass(words, [{"at": 1.9, "dur": 1.0, "text": "*SHOCKED*"}], "Hook", "@x", 5.0, "neon_wanted",
                       "FF2BD6", True, 960)
    caps = [l for l in ass.splitlines() if l.startswith("Dialogue: 0,")]
    assert all("\\pos(540,960)" in l for l in caps)
    assert any("250000" in l and "\\c&H000AD6FF" in l for l in caps)    # yellow FFD60A as BGR
    assert not any("BRO" in l for l in caps)                            # the label owns that moment
    assert "*SHOCKED*" in ass and "HOOK" in ass
    full = ns.build_ass(words, [], "Hook", "", 5.0, "neon_wanted", "FF2BD6", False, 960)
    assert ",Bar," in full and ",Glow," in full                         # neon brand: title bar + glow


def test_cut_interval_and_checker():
    assert ns.cut_interval(0) == 1.91
    assert ns.cut_interval(28) == 4.0                 # source already cuts fast
    assert ns.check(31, 1.9)[0] is None
    assert ns.check(60, 1.9)[0] == 2.85               # too choppy -> slower


def test_lerp_expr():
    e = ns.lerp_expr([(1.0, 100.0), (2.0, 200.0)])
    assert e.startswith("100.0+(100.000)*(min(max(t,1.00),2.00)-1.00)")


def test_main_cmd_split_has_quiet_and_zoom():
    c = ns.main_cmd("s.mp4", "a.ass", "/f", "o.mp4", 1920, 1080, 10.0, True, (0.77, 0.04, 0.2, 0.28),
                    [(0, 0.5)], zooms=[(1.0, 2.0)], quiet=[(5.0, 6.0)])
    fc = c[c.index("-filter_complex") + 1]
    assert "vstack" in fc and "between(t,5.00,6.00)" in fc and "between(t,1.00,2.00)" in fc
