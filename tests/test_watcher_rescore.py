from datetime import datetime, timedelta, timezone

from agents import watcher

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def mom(mid, vid, start, end, hours_ago=2, **kw):
    t = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return dict({"moment_id": mid, "video_id": vid, "start_s": start, "end_s": end, "source": "watcher",
                 "gate_status": "ready", "watched_at": t, "created_at": t, "story": "", "kallaway": "7.5",
                 "title": "GTA 6 stream", "channel_title": "Kai", "quality": 8, "stickers": "[]"}, **kw)


def test_rescore_jobs_picks_right_rows_and_groups():
    ms = [mom("a1", "a", 100, 118), mom("a2", "a", 300, 320), mom("b1", "b", 50, 70, hours_ago=1),
          mom("old", "a", 500, 520, hours_ago=60),                 # too old
          mom("done", "a", 600, 620, story="7.0"),                  # already scored
          mom("rej", "a", 700, 720, gate_status="rejected_low"),    # not ready
          mom("sig", "a", 800, 820, source="signal")]               # not a Watcher moment
    ms += [mom(f"c{i}", "c", i * 100, i * 100 + 15) for i in range(7)]   # 7 clips -> 2 calls
    jobs = watcher.rescore_jobs(ms, NOW, 48)
    ids = sorted(r["moment_id"] for j in jobs for r in j["rows"])
    assert ids == sorted(["a1", "a2", "b1"] + [f"c{i}" for i in range(7)])
    assert jobs[0]["video_id"] == "b"                                 # newest first
    assert [len(j["windows"]) for j in jobs if j["video_id"] == "c"] == [5, 2]
    a = next(j for j in jobs if j["video_id"] == "a")
    assert a["windows"] == [(100.0, 118.0), (300.0, 320.0)]


def test_rescore_updates_only_score_columns():
    job = {"rows": [mom("a1", "a", 100, 118), mom("a2", "a", 300, 320, kallaway="")]}
    answer = {"scores": [
        {"segment": 0, "hook_strange": 8, "stakes": 6, "escalation": 7, "turn": 9, "promise_paid": 10,
         "shows_not_tells": 2, "face_reaction": 9, "talking": 6, "clear_target": 3, "surprise": 1},
        {"segment": 1, "hook_strange": 5, "subject_fast": 8, "surprise": 6},
        {"segment": 7, "hook_strange": 9}, {"segment": "x"}]}
    u = watcher.rescore_updates(answer, job)
    assert u == {"a1": {"story": 7.0, "style_fit": 6.0},            # kallaway already there: untouched
                 "a2": {"story": 5.0, "kallaway": 7.0}}             # missing kallaway filled, no style_fit given
    assert all(set(v) <= {"story", "style_fit", "kallaway"} for v in u.values())


def test_rescore_prompt_and_schema():
    job = {"video_id": "a", "title": "T", "channel_title": "C", "windows": [(100, 118)],
           "rows": [mom("a1", "a", 100, 118, kallaway="")]}
    p = watcher.rescore_prompt(job)
    assert "Do not pick new moments" in p and "hook_strange" in p and "face_reaction" in p and "subject_fast" in p
    props = watcher.RESCORE_SCHEMA["properties"]["scores"]["items"]["properties"]
    assert all(k in props for k in watcher.STORY + watcher.STYLE_FIT + watcher.KALLAWAY)
    assert "start" not in props and "quality" not in props


class FakeGem:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def generate_json(self, parts, prompt, schema):
        self.calls += 1
        return self.answers.pop(0), "flash-lite"


def test_rescore_caps_calls_and_skips_errors():
    from lib.gemini import GeminiError

    class G(FakeGem):
        def generate_json(self, parts, prompt, schema):
            if self.calls == 0:
                self.calls += 1
                raise GeminiError("boom")
            return super().generate_json(parts, prompt, schema)
    jobs = [{"video_id": v, "title": "t", "channel_title": "c", "windows": [(0, 15)],
             "rows": [mom(v + "1", v, 0, 15)]} for v in "xyz"]
    g = G([{"scores": [{"segment": 0, "hook_strange": 6, "face_reaction": 8}]}])
    upd, notes = watcher.rescore(g, jobs, cap=2)
    assert upd == {"y1": {"story": 6.0, "style_fit": 8.0}}
    assert any("left unscored" in n for n in notes) and any("1 more video" in n for n in notes)


def test_main_build_prompt_still_has_story_text():
    from tests.test_watcher import RULES, cand
    p = watcher.build_prompt(cand("a"), [], RULES)
    assert "hook_strange" in p and "{STORY_TEXT}" not in p


def test_main_rescore_end_to_end(monkeypatch):
    """main(['rescore']) on fake sheets: only story / style_fit / missing kallaway change."""
    from datetime import datetime as dt
    from lib import sheets
    from lib.schema import TABS
    from tests.fakes import FakeSpreadsheet, FakeWorksheet

    def tab(name, rows):
        head = TABS[name]
        return FakeWorksheet(name, [head] + [[str(r.get(h, "")) for h in head] for r in rows], cols=len(head))
    now = dt.now(timezone.utc)
    t = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [dict(mom("v1-g100", "v1", 100, 118), watched_at=t, created_at=t),
            dict(mom("v1-g300", "v1", 300, 320, gate_status="rejected_low"), watched_at=t, created_at=t)]
    ss = FakeSpreadsheet([tab("Moments", rows), tab("Candidates", []), tab("Batch", []), tab("Posted", []),
                          tab("Playbook", [])])
    before = ss.worksheet("Moments").get_all_records()
    monkeypatch.setattr(sheets, "get_client", lambda: None)
    monkeypatch.setattr(sheets, "open_sheet", lambda c, i: ss)

    class G:
        calls_this_run = 0

        def __init__(self, *a, **k):
            pass

        def remaining(self, *a):
            return 40

        def generate_json(self, parts, prompt, schema):
            G.calls_this_run += 1
            assert "Do not pick new moments" in prompt and len(parts) == 1
            return {"scores": [{"segment": 0, "hook_strange": 8, "turn": 6, "face_reaction": 9}]}, "lite"
    monkeypatch.setattr(watcher, "Gemini", G)
    assert watcher.main(["rescore"]) == 0
    after = ss.worksheet("Moments").get_all_records()
    assert G.calls_this_run == 1
    assert str(after[0]["story"]) == "7.0" and str(after[0]["style_fit"]) == "9.0"
    for b, a in zip(before, after):
        changed = {k for k in b if str(b[k]) != str(a[k])}
        assert changed <= {"story", "style_fit", "kallaway"}
    assert after[1]["story"] == ""            # rejected moment untouched
