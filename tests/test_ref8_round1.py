"""8 Dec review round 1 (owner's 8 clips vs the 16 references): text never blurs, short labels, clean end,
early first cut + caption hold cap, part-time facecams, full graphics, source caption crop, story gate."""
from datetime import datetime, timezone

from agents import decider
from lib import newstyle as ns
from lib import reframe


def W(word, a, b):
    return {"word": word, "start": a, "end": b}


def test_labels_and_stickers_cut_to_three_words():
    p = ns.clean_plan({"labels": [{"at": 1, "text": "*cash & checking balance lost now*"}],
                       "stickers": [{"at": 2, "text": "the worst ending ever made"}]}, 10)
    assert p["labels"][0]["text"] == "*CASH CHECKING BALANCE*"
    assert p["stickers"][0]["text"] == "THE WORST ENDING"


def test_long_label_shrinks_to_fit():
    assert ns.fit_size("*SHOCKED*", 102) == 102
    assert ns.fit_size("*" + "X" * 40 + "*", 102) < 102


def test_clean_end_prefers_finished_sentence_never_trailing_words():
    words = [W("look", 8.0, 8.3), W("dollars.", 9.5, 9.75), W("and", 9.8, 10.0), W("then", 10.1, 10.3),
             W("the", 10.4, 10.65)]
    assert ns.clean_end(words, 12.0) == 9.75          # not after 'the' + silence
    assert ns.clean_end([W("go", 1, 1.2), W("now", 3, 3.2)], 9.0) is None      # short clip: untouched
    ends_ok = [W("a", 1, 1.2), W("done.", 9, 9.3)]
    assert ns.clean_end(ends_ok, 12.0) is None          # already ends on a sentence with room after it


def test_clean_end_falls_back_to_a_pause_between_words():
    words = [W("so", 8.0, 8.4), W("next", 9.2, 9.5), W("we", 9.6, 9.8), W("go", 9.9, 14.9)]
    assert ns.clean_end(words, 15.0) == 8.75


def test_caption_hold_capped():
    ass = ns.build_ass([W("utra", 1.0, 3.0)], [], "", "", 5.0, "wasted_again", "FF3B30", False, 960, {})
    line = [l for l in ass.splitlines() if l.startswith("Dialogue: 0")][0]
    assert ",0:00:01.00,0:00:01.70," in line


def test_first_framing_cut_is_early():
    cuts = ns.framing_cuts([W("a", 0.3, 0.5), W("b", 2.0, 2.2)], 8.0, every=1.9)
    assert cuts[0][0] <= 0.3


def test_whip_blur_runs_before_the_captions_and_caption_bar_crop():
    cmd = ns.main_cmd("s.mp4", "a.ass", "f", "o.mp4", 1920, 1080, 10, True, whips=[2.0, 5.0], crop_top=0.8)
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert fc.index("avgblur") < fc.index("ass=")
    assert "crop=1920:864:0:0" in fc


def test_source_captions_top_kept_only_when_sane():
    assert ns.clean_plan({"source_captions_top": 0.8}, 10)["source_captions_top"] == 0.8
    assert ns.clean_plan({"source_captions_top": 0.2}, 10)["source_captions_top"] == 0
    assert ns.clean_plan({}, 10)["source_captions_top"] == 0


def test_full_graphics_always_get_an_emoji():
    p = ns.ensure_graphics({"reactions": [4.0], "labels": [{"at": 3.8, "dur": 1.5, "text": "*X*"}]}, 12, [7.0],
                           "busted_again")
    assert p["emoji"][0]["char"] == "🤡" and p["emoji"][0]["at"] == 7.0
    keep = {"emoji": [{"at": 2, "dur": 1.2, "char": "💀"}]}
    assert ns.ensure_graphics(keep, 12, [], "wasted_again")["emoji"] == keep["emoji"]
    assert ns.ensure_graphics({}, 10, [], "wasted_again")["emoji"][0]["at"] == 6.0


def test_prompt_asks_for_heavy_graphics():
    assert "REQUIRED" in ns.EDITOR_PROMPT and "source_captions_top" in ns.EDITOR_PROMPT


def test_facecam_absent_spans():
    # 16 samples over 16 s, face seen in 0-5 and 9-15: off screen 6-8 (3 samples); one miss at 12 ignored
    hits = [0, 1, 2, 3, 4, 5, 9, 10, 11, 13, 14, 15]
    assert reframe.absent_spans(hits, 16, 1.0, 16.0) == [(5.5, 8.5)]


def test_story_gate_blocks_weak_stories_only():
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    cfg = {"label_bonus": {}, "age_penalty_per_hour": 0, "partly_clipped_penalty": 0, "max_moment_age_hours": 48,
           "max_per_video": 2, "max_per_creator": 3, "min_story": 6}
    base = {"source": "watcher", "gate_status": "ready", "quality": 7, "created_at": "2026-12-08T10:00:00Z"}
    ms = [dict(base, moment_id="a", video_id="a", story=5.5), dict(base, moment_id="b", video_id="b", story=7),
          dict(base, moment_id="c", video_id="c", story="")]
    got = {m["moment_id"] for m in decider.pick(ms, [], {}, now, cfg, 10)}
    assert got == {"b", "c"}
