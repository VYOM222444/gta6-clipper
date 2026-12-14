from lib import skills
from lib.config import load_settings


def f(**kw):
    base = {"slow_motion": False, "loop_ending": False, "zoom_ins": 0, "sound_effects": ["none"],
            "layout": "blurred_background", "background_music": True}
    base.update(kw)
    return base


def test_report_ranks_missing_tricks_winners_use_more():
    win = [f(slow_motion=True, zoom_ins=3)] * 6 + [f(loop_ending=True)] * 3 + [f()] * 1
    avg = [f(zoom_ins=2)] * 2 + [f()] * 8
    g = skills.report(win, avg)
    by = {x["key"]: x for x in g}
    assert by["slow_motion"]["verdict"] == "BUILD NEXT"          # 60% vs 0%, can't do
    assert by["loop_ending"]["verdict"] == "HAVE IT"             # 30% vs 0%, built 2026-11-27
    assert by["zoom_ins"]["verdict"] == "HAVE IT"
    assert by["background_music"]["verdict"] == "NOT FOR US"
    assert g[0]["key"] == "slow_motion"                          # biggest missing gap first


def test_small_or_equal_use_is_skipped_and_too_few_winners_gives_nothing():
    win = [f(slow_motion=True)] * 2 + [f()] * 8
    avg = [f(slow_motion=True)] * 2 + [f()] * 8
    assert {x["key"]: x for x in skills.report(win, avg)}["slow_motion"]["verdict"] == "SKIP"
    assert skills.report([f()] * 3, [f()] * 3) == []


def test_playbook_rows():
    rows = skills.playbook_rows(skills.report([f(slow_motion=True)] * 10, [f()] * 10), "src", "now")
    assert rows[0]["rule_id"] == "gaps.slow_motion"
    assert rows[0]["rule"].startswith("#1 BUILD NEXT: slow motion inside the clip - winners 100% vs average 0%")
    assert rows[0]["value"] == "+1.00"


# Renderer switches (settings.render.edits.experiments) -> the tricks they add (SKILLS keys)
SWITCH_TRICKS = {"shake": ["screen_shake"], "freeze": ["freeze_frame"], "loop": ["loop_ending"],
                 "memesfx": ["sfx_meme_sound", "sfx_ding"], "stickers": ["emoji_or_stickers"],
                 "oneword": ["captions"], "centrelock": ["layout_fill"]}


def test_tricks_the_renderer_adds_count_as_built():
    """A trick the Renderer puts on clips must never be reported as 'not built yet'. 13 Dec: alerts.new_trick
    asked the owner for emoji / sticker examples while every ref8 clip had emoji + stickers (Batch tags) and
    the classic stickers skill was at 1.0."""
    render = load_settings()["render"]
    for switch, share in render["edits"]["experiments"].items():
        for key in SWITCH_TRICKS.get(switch, []) if share > 0 else []:
            assert skills.SKILLS[key][2], f"{switch} is on, but lib/skills says {key} is not built"
    if render.get("style_mode") == "ref8":            # Gemini graphics: emoji, stickers, labels on every clip
        assert skills.SKILLS["emoji_or_stickers"][2]
    if (render.get("reframe") or {}).get("split_share", 0) > 0:
        assert skills.SKILLS["split_screen_facecam"][2]


def test_ref8_cut_pace_counts_as_fast_cuts():
    """14 Dec: alerts.new_trick asked the owner for 'fast cuts (8+ cuts)' examples (#1 viral for stream clips)
    while ref8 cuts every clip at the references' pace (31.4/min): a 15 s clip with no cuts of its own gets 8."""
    from lib import newstyle
    render = load_settings()["render"]
    if render.get("style_mode") != "ref8":
        return
    every = newstyle.cut_interval(0, render["ref8"])
    assert len(newstyle.framing_cuts([], 15.0, every=every)) >= 8
    assert skills.SKILLS["fast_cuts"][2], "ref8 cuts fast, but lib/skills says fast_cuts is not built"
