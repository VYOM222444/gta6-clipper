from datetime import datetime, timezone

from agents import decider, watcher


def test_kallaway_score_and_warnings():
    m = {"subject_fast": 8, "surprise": 9, "payoff_fast": 7, "works_muted": 6, "emotion": 10, "clean_end": 8,
         "is_cutscene": True, "gta_on_screen": False, "gore_or_sexual": False}
    assert watcher.kallaway_score(m) == 8.0
    assert watcher.warnings(m) == "cutscene, no GTA on screen"
    assert watcher.kallaway_score({}) == "" and watcher.warnings({}) == ""


def test_low_kallaway_ranks_lower_never_rejected():
    cfg = {"label_bonus": {}, "age_penalty_per_hour": 0, "partly_clipped_penalty": 0, "kallaway_weight": 0.3}
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    hi = decider.moment_score({"quality": 7, "kallaway": 9}, "", now, cfg)
    lo = decider.moment_score({"quality": 7, "kallaway": 3}, "", now, cfg)
    plain = decider.moment_score({"quality": 7}, "", now, cfg)
    assert hi > plain > lo
    m = {"quality": 7, "standalone": True, "is_cutscene": True, "gta_on_screen": False}
    wcfg = {"min_quality": 5, "overlap_seconds": 30}
    assert watcher.gate(m, "v", 0, "", set(), set(), wcfg) == "ready"


def test_split_neighbours_both_ready_but_overlaps_rejected():
    from tests.test_watcher import RULES, NOW, cand, gm
    job = {"candidate": cand("a"), "windows": [], "signal_rows": []}
    answer = {"moments": [gm(start=100, end=115), gm(start=116, end=130), gm(start=102, end=118)]}
    used = set()
    rows = watcher.moments_from_answer(answer, job, used, set(), RULES, NOW)
    assert [r["gate_status"] for r in rows] == ["ready", "ready", "rejected_used"]
    assert {s for _, s in used} == {100, 116}   # 8 Dec: minimum 8 s, so the 2nd clip (14 s) is not padded


def test_prompt_has_kallaway_structure():
    from tests.test_watcher import RULES, cand
    p = watcher.build_prompt(cand("a"), [], RULES)
    assert "HOOK (0-2 s)" in p and "Up to 3 s of" in p and "two moments" in p and "clean_end" in p
