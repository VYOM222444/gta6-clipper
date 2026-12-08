from datetime import datetime, timezone

from agents import decider, watcher


def test_story_and_style_fit_scores():
    m = {"hook_strange": 8, "stakes": 6, "escalation": 7, "turn": 9, "promise_paid": 10, "shows_not_tells": 2,
         "face_reaction": 9, "talking": 3, "clear_target": 12}
    assert watcher.avg_score(m, watcher.STORY) == 7.0
    assert watcher.avg_score(m, watcher.STYLE_FIT) == 7.3      # 12 clamped to 10
    assert watcher.avg_score({}, watcher.STORY) == ""


def test_rows_carry_story_scores():
    from tests.test_watcher import RULES, NOW, cand, gm
    job = {"candidate": cand("a"), "windows": [], "signal_rows": []}
    answer = {"moments": [dict(gm(start=100, end=118), hook_strange=9, turn=7, face_reaction=8)]}
    row = watcher.moments_from_answer(answer, job, set(), set(), RULES, NOW)[0]
    assert row["story"] == 8.0 and row["style_fit"] == 8.0
    props = watcher.SCHEMA["properties"]["moments"]["items"]["properties"]
    assert all(k in props for k in watcher.STORY + watcher.STYLE_FIT)


def test_prompt_has_story_and_style_rules():
    from tests.test_watcher import RULES, cand
    p = watcher.build_prompt(cand("a"), [], RULES)
    assert "hook_strange" in p and "promise_paid" in p and "face_reaction" in p and "start ON the action" in p


def test_story_ranks_never_rejects():
    cfg = {"label_bonus": {}, "age_penalty_per_hour": 0, "partly_clipped_penalty": 0,
           "story_weight": 0.3, "style_fit_weight": 0.15}
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    hi = decider.moment_score({"quality": 7, "story": 9, "style_fit": 9}, "", now, cfg)
    lo = decider.moment_score({"quality": 7, "story": 2, "style_fit": 2}, "", now, cfg)
    plain = decider.moment_score({"quality": 7}, "", now, cfg)
    assert hi > plain > lo
    assert decider.moment_score({"quality": 8, "story": 2}, "", now, cfg) > \
        decider.moment_score({"quality": 7, "story": 4}, "", now, cfg)   # quality still leads
