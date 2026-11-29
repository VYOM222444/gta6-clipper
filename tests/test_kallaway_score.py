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
