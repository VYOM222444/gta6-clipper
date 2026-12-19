from datetime import datetime, timezone

from agents import watcher
from lib.config import load_rules

RULES = load_rules()
NOW = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)


def cand(vid, kind="long", score="10", dur="900", title="GTA 6 police chase", status="new"):
    return {"video_id": vid, "kind": kind, "score": score, "duration_s": dur, "title": title,
            "status": status, "channel_title": "Creator", "channel_id": "UC" + vid}


def sig(vid, start, end, strength, status="pending", signal="chat"):
    return {"moment_id": f"{vid}-{start}", "video_id": vid, "start_s": str(start), "end_s": str(end),
            "source": "signal", "signal": signal, "strength": str(strength), "gate_status": status}


def test_pick_jobs_signals_first_then_whole_videos():
    cands = [cand("a", kind="live_vod", dur="20000"), cand("b", score="99"), cand("c", dur="5000"),
             cand("d", status="watched"), cand("e", title="GTA 5 #gta6"), cand("f", kind="short", dur="30")]
    moments = [sig("a", 100, 160, 3), sig("a", 900, 950, 8), sig("a", 50, 80, 1, status="watched"),
               sig("zz", 1, 2, 9)]
    jobs = watcher.pick_jobs(cands, moments, RULES)
    assert [j["candidate"]["video_id"] for j in jobs] == ["a", "b"]
    assert jobs[0]["windows"] == [(100.0, 160.0), (900.0, 950.0)]
    assert jobs[1]["windows"] == []


def test_max_windows_per_call():
    moments = [sig("a", i * 100, i * 100 + 50, i) for i in range(9)]
    job = watcher.pick_jobs([cand("a")], moments, RULES)[0]
    assert len(job["windows"]) == RULES["watcher"]["max_windows_per_call"]
    assert job["windows"][0][0] == 400.0   # strongest 5 kept, sorted by time


def test_prompt_lists_segments():
    p = watcher.build_prompt(cand("a"), [(100, 160), (3700, 3760)], RULES)
    assert "segment 0: 1:40-2:40" in p and "segment 1: 1:01:40-1:02:40" in p
    assert "START OF THAT SEGMENT" in p
    assert "whole video" in watcher.build_prompt(cand("a"), [], RULES)


def test_to_absolute_relative_and_absolute_answers():
    w = [(100.0, 160.0), (900.0, 950.0)]
    assert watcher.to_absolute({"segment": 1, "start": 5, "end": 25}, w) == (905.0, 925.0)
    assert watcher.to_absolute({"segment": 0, "start": 110, "end": 140}, w) == (110.0, 140.0)
    assert watcher.to_absolute({"segment": 7, "start": 1, "end": 2}, w) is None
    assert watcher.to_absolute({"segment": 0, "start": 30, "end": 50}, []) == (30.0, 50.0)


def test_fit_length():
    assert watcher.fit_length(10, 200, 15, 30) == (10, 40)
    assert watcher.fit_length(10, 25, 15, 30) == (10, 25)          # already long enough
    assert watcher.fit_length(10, 15, 15, 30) == (7, 22)            # 3 s lead-in, rest after
    assert watcher.fit_length(10, 13, 15, 30) == (7, 22)
    assert watcher.fit_length(1, 5, 15, 30) == (0, 15)              # can't go before 0
    assert watcher.fit_length(-3, 20, 15, 30) == (0, 20)


def test_clip_range_per_content_type():
    assert watcher.clip_range("chaos", RULES) == tuple(RULES["clip_length_seconds"]["chaos"])
    w = RULES["watcher"]
    assert watcher.clip_range("other", RULES) == (w["clip_min_seconds"], w["clip_max_seconds"])


def gm(**kw):
    m = {"segment": 0, "start": 5, "end": 30, "what_happens": "cop car flips", "content_type": "chaos",
         "style_tags": ["police chase"], "quality": 8, "standalone": True, "has_promo": False,
         "hook_idea": "GTA 6 cops are insane"}
    m.update(kw)
    return m


def test_moments_from_answer_gates():
    job = {"candidate": cand("a"), "windows": [(100.0, 160.0)], "signal_rows": [sig("a", 100, 160, 5, signal="chat+comments")]}
    answer = {"moments": [gm(), gm(start=40, end=55, has_promo=True), gm(start=10, end=30, quality=3),
                          gm(start=50, end=59, standalone=False)]}
    used = {("a", 500.0)}
    rows = watcher.moments_from_answer(answer, job, used, set(), RULES, NOW)
    status = [r["gate_status"] for r in rows]
    assert status == ["ready", "rejected_promo", "rejected_low", "rejected_context"]
    r = rows[0]
    assert r["moment_id"] == "a-g105" and r["start_s"] == 105 and r["end_s"] == 130
    assert r["source"] == "watcher" and r["signal"] == "chat+comments"
    assert r["url"] == "https://youtu.be/a?t=105" and r["style_tags"] == "police chase"


def test_used_and_blocklist():
    job = {"candidate": cand("a"), "windows": [], "signal_rows": []}
    rows = watcher.moments_from_answer({"moments": [gm(start=100, end=120)]}, job, {("a", 110.0)}, set(), RULES, NOW)
    assert rows[0]["gate_status"] == "rejected_used" and rows[0]["signal"] == "whole"
    rows = watcher.moments_from_answer({"moments": [gm()]}, job, set(), {"UCa"}, RULES, NOW)
    assert rows[0]["gate_status"] == "rejected_blocklist"


def test_used_spans_from_batch_and_posted():
    moments = [{"moment_id": "m1", "video_id": "v", "start_s": "40"}]
    spans = watcher.used_spans([{"video_id": "b", "start_s": "10"}], [{"moment_id": "m1"}], moments)
    assert spans == {("b", 10.0), ("v", 40.0)}


class FakeGem:
    def __init__(self, answers, budget=10):
        self.answers, self.calls_this_run, self.budget, self.used = answers, 0, budget, 0

    def remaining(self):
        return self.budget - self.used

    def generate_json(self, parts, prompt, schema):
        self.calls_this_run += 1
        self.used += 1
        return self.answers.pop(0), "gemini-test"


def test_run_respects_per_run_cap_and_marks_watched():
    jobs = watcher.pick_jobs([cand("a"), cand("b"), cand("c")], [sig("a", 100, 160, 5)], RULES)
    gem = FakeGem([{"moments": [gm()]}, {"moments": []}, {"moments": [gm()]}])
    rows, wsig, wvid, notes = watcher.run(gem, jobs, set(), set(), RULES, 2, NOW)
    assert gem.calls_this_run == 2
    assert wsig == {"a-100": "watched"} and set(wvid) == {"a", "b"}
    assert len(rows) == 1


def test_run_parallel_waves_failures_and_time_limit():
    import copy
    from lib.gemini import GeminiError, Transient

    class MixedGem(FakeGem):
        def generate_json(self, parts, prompt, schema):
            self.calls_this_run += 1
            self.used += 1
            vid = parts[0]["fileData"]["fileUri"].split("=")[-1]
            if vid == "a":
                raise Transient("503 busy")
            if vid == "b":
                raise GeminiError("bad request")
            return {"moments": [gm()]}, "m"
    rules = copy.deepcopy(RULES)
    rules["watcher"]["parallel_calls"] = 2
    jobs = watcher.pick_jobs([cand("a", score="9"), cand("b", score="8"), cand("c", score="7"),
                              cand("d", score="6")], [], rules)
    ticks = iter([0, 0, 30 * 60])
    rows, wsig, wvid, notes = watcher.run(MixedGem([]), jobs, set(), set(), rules, 8, NOW,
                                          max_minutes=22, clock=lambda: next(ticks))
    assert wvid["a"] == "watch_retry"           # busy: retried next run
    assert wvid["b"] == "watch_failed"
    assert "c" not in wvid and "d" not in wvid  # second wave never started (time limit)
    assert any("stopped after 22 min" in n for n in notes)


def test_timeout_becomes_gemini_error(monkeypatch):
    import socket
    from lib import gemini

    def boom(*a, **k):
        raise socket.timeout("timed out")
    monkeypatch.setattr(gemini.urllib.request, "urlopen", boom)
    import pytest
    with pytest.raises(gemini.Transient, match="no answer"):
        gemini._http_post("https://example.invalid/x", {}, "k", timeout=1)


def test_video_gemini_cannot_open_yet_is_retried_then_given_up():
    # Live mode: Signals runs the minute a stream's chat ends, before YouTube has published the
    # recording, so Gemini answers 403. That must not throw the stream's chat moments away.
    from lib.gemini import NotAccessible

    class NotYetGem(FakeGem):
        def generate_json(self, parts, prompt, schema):
            self.calls_this_run += 1
            raise NotAccessible("403 PERMISSION_DENIED: The caller does not have permission")
    fresh = {**sig("a", 100, 160, 5), "created_at": "2026-11-20T11:30:00Z"}   # found 30 min ago
    jobs = watcher.pick_jobs([cand("a", kind="live_vod", dur="0")], [fresh], RULES)
    _, wsig, wvid, notes = watcher.run(NotYetGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_wait"} and wsig == {}      # windows stay pending
    assert any("retry next run" in n for n in notes)
    assert watcher.pick_jobs([cand("a", kind="live_vod", status="watch_wait")], [fresh], RULES)
    old = {**fresh, "created_at": "2026-11-19T06:00:00Z"}   # still 403 after a day: give up
    jobs = watcher.pick_jobs([cand("a", kind="live_vod", status="watch_wait")], [old], RULES)
    _, _, wvid, _ = watcher.run(NotYetGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_failed"}
    jobs = watcher.pick_jobs([cand("b")], [], RULES)         # whole video, no Signals window
    _, _, wvid, _ = watcher.run(NotYetGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"b": "watch_failed"}


def test_normal_upload_refused_twice_is_given_up():
    # 13-14 Dec: Gemini answered 403 for two long uploads (-G3CZGKilpI published 15 h before the first try,
    # LDdxaVOHa-U 8 h) on every run, 8 calls in 13 h, and each new Signals window restarted the 24 h wait.
    # A normal upload has no recording to wait for; a stream still waits for its recording.
    from lib.gemini import NotAccessible

    class NoGem(FakeGem):
        def generate_json(self, parts, prompt, schema):
            self.calls_this_run += 1
            raise NotAccessible("403 PERMISSION_DENIED: The caller does not have permission")
    fresh = {**sig("a", 100, 160, 5), "created_at": "2026-11-20T11:30:00Z"}   # found 30 min ago
    jobs = watcher.pick_jobs([cand("a", kind="long", dur="4818")], [fresh], RULES)
    _, wsig, wvid, _ = watcher.run(NoGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_wait"} and wsig == {}          # first refusal: one more try next run
    jobs = watcher.pick_jobs([cand("a", kind="long", dur="4818", status="watch_wait")], [fresh], RULES)
    _, wsig, wvid, notes = watcher.run(NoGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_failed"} and wsig == {}        # second refusal: given up
    assert any("refused twice" in n for n in notes)
    assert not watcher.pick_jobs([cand("a", kind="long", dur="4818", status="watch_failed")], [fresh], RULES)
    stream = {**fresh, "moment_id": "s-100", "video_id": "s"}
    jobs = watcher.pick_jobs([cand("s", kind="live_vod", dur="0", status="watch_wait")], [stream], RULES)
    _, _, wvid, _ = watcher.run(NoGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"s": "watch_wait"}                          # a stream keeps waiting for its recording


def test_stream_recording_not_processed_yet_waits_instead_of_failing(monkeypatch, tmp_path):
    # 2 Dec 20:37 UTC: live mode asked Gemini about RUglDhbZ7S4 a minute after its chat ended and got
    # 400 "no supported video format" (YouTube hadn't processed the recording yet): the video became
    # watch_failed and its 5 chat windows (431 messages) were never watched. Real client, real
    # parsing of Google's error answer.
    import io
    import json
    import urllib.error

    from lib import gemini

    def not_processed(*a, **k):
        body = json.dumps({"error": {"status": "INVALID_ARGUMENT", "message": "The YouTube video cannot "
                                     "be processed: no supported video format is available for it."}}).encode()
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))
    monkeypatch.setattr(gemini.urllib.request, "urlopen", not_processed)
    gem = gemini.Gemini(["m1", "m2"], 10, "watcher", api_key="K",
                        usage=gemini.Usage(tmp_path / "usage.json"), retry_wait=None)
    fresh = {**sig("a", 100, 160, 5), "created_at": "2026-11-20T11:59:00Z"}   # found 1 min ago
    jobs = watcher.pick_jobs([cand("a", kind="live_vod", dur="0")], [fresh], RULES)
    _, wsig, wvid, notes = watcher.run(gem, jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_wait"} and wsig == {}      # windows stay pending: retried next run
    assert gem.calls_this_run == 2                         # each model asked once: all refused
    assert any("retry next run" in n for n in notes)


def test_video_flash_refuses_is_watched_by_flash_lite(monkeypatch, tmp_path):
    # 14 Dec: Flash answered 403 for LDdxaVOHa-U (CoryxKenshin) at 07:06 and 08:33 UTC; at 13:06 Flash was busy, the
    # request went to Flash-Lite, which opened it: 7 ready moments in 24 h. Real client, real error parsing:
    # the refused video must reach the next model in the same run, not wait (or be given up as a refused upload).
    import io
    import json
    import urllib.error

    from lib import gemini

    asked = []

    def answer(req, timeout=None):
        model = req.full_url.split("/models/")[1].split(":")[0]
        asked.append(model)
        if model == "gemini-3.8-flash":
            body = json.dumps({"error": {"status": "PERMISSION_DENIED",
                                         "message": "The caller does not have permission"}}).encode()
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(body))
        resp = {"candidates": [{"content": {"parts": [{"text": json.dumps({"moments": [gm()]})}]}}]}
        return io.BytesIO(json.dumps(resp).encode())
    monkeypatch.setattr(gemini.urllib.request, "urlopen", answer)
    gem = gemini.Gemini(["gemini-3.8-flash", "gemini-flash-lite-latest"], 15, "watcher", api_key="K",
                        usage=gemini.Usage(tmp_path / "usage.json"), retry_wait=None,
                        model_budgets={"gemini-flash-lite-latest": 30})
    fresh = {**sig("a", 100, 160, 5), "created_at": "2026-11-20T11:30:00Z"}
    for status in ("new", "watch_wait"):     # also an upload refused before: no longer given up
        asked.clear()
        jobs = watcher.pick_jobs([cand("a", kind="long", dur="8198", status=status)], [fresh], RULES)
        rows, wsig, wvid, notes = watcher.run(gem, jobs, set(), set(), RULES, 4, NOW)
        assert asked == ["gemini-3.8-flash", "gemini-flash-lite-latest"]
        assert wvid == {"a": "watched"} and wsig == {"a-100": "watched"}
        assert [r["gate_status"] for r in rows] == ["ready"]
        assert any("[gemini-flash-lite-latest]" in n for n in notes)


def test_busy_twice_gives_up_and_failed_videos_are_skipped():
    from lib.gemini import Transient

    class BusyGem(FakeGem):
        def generate_json(self, parts, prompt, schema):
            self.calls_this_run += 1
            raise Transient("503 busy")
    jobs = watcher.pick_jobs([cand("a", status="watch_retry")], [sig("a", 100, 160, 5)], RULES)
    _, _, wvid, _ = watcher.run(BusyGem([]), jobs, set(), set(), RULES, 4, NOW)
    assert wvid == {"a": "watch_failed"}
    assert watcher.pick_jobs([cand("a", status="watch_failed")], [sig("a", 100, 160, 5)], RULES) == []


def test_viral_tricks_in_prompt_and_trick_fit_saved():
    rules = {**RULES, "viral_tricks": [{"key": "screen_shake", "name": "screen shake"},
                                       {"key": "loop_ending", "name": "loop ending"}]}
    p = watcher.build_prompt(cand("a"), [], rules)
    assert "1. screen shake: needs one violent hit" in p and "2. loop ending" in p
    assert "`trick_fit`" in p and "never on the tricks" in p
    assert "trick_fit" not in watcher.build_prompt(cand("a"), [], RULES)
    job = {"candidate": cand("a"), "windows": [(100.0, 160.0)], "signal_rows": [sig("a", 100, 160, 5)]}
    rows = watcher.moments_from_answer({"moments": [gm(trick_fit=14, fit_note="big crash"), gm(start=40, end=55)]},
                                       job, set(), set(), rules, NOW)
    assert rows[0]["trick_fit"] == 10 and rows[0]["fit_note"] == "big crash"
    assert rows[1]["trick_fit"] == ""          # Gemini didn't rate it
    plain = watcher.moments_from_answer({"moments": [gm(trick_fit=9)]}, job, set(), set(), RULES, NOW)
    assert plain[0]["trick_fit"] == ""          # no viral tricks known -> nothing saved


def test_dropped_connection_does_not_crash_the_run(tmp_path, monkeypatch):
    # 29 Nov 14:52 UTC: Google closed the connection while answering one video; the raw
    # http.client.RemoteDisconnected escaped the thread pool and crashed the whole run, so the
    # other videos' answers in that run were lost too. Now: that video is "busy" (retried next
    # run) and every other answer is kept.
    import copy
    import http.client
    import io
    import json
    from lib import gemini

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        uri = json.loads(req.data)["contents"][0]["parts"][0]["fileData"]["fileUri"]
        if uri.endswith("=a"):
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        answer = {"candidates": [{"content": {"parts": [{"text": json.dumps({"moments": [gm()]})}]}}]}
        return Resp(json.dumps(answer).encode())
    monkeypatch.setattr(gemini.urllib.request, "urlopen", urlopen)
    gem = gemini.Gemini(["flash", "lite"], 10, "watcher", api_key="K",
                        usage=gemini.Usage(tmp_path / "u.json", now=NOW), sleep=lambda s: None)
    rules = copy.deepcopy(RULES)
    rules["watcher"]["parallel_calls"] = 2      # both videos in one wave, like the crashed run
    jobs = watcher.pick_jobs([cand("a", score="9"), cand("c", score="7")],
                             [sig("a", 100, 160, 5), sig("c", 300, 360, 5)], rules)
    rows, wsig, wvid, notes = watcher.run(gem, jobs, set(), set(), rules, 8, NOW)
    assert wvid == {"a": "watch_retry", "c": "watched"}
    assert wsig == {"c-300": "watched"}           # a's windows stay pending for the next run
    assert [r["video_id"] for r in rows] == ["c"]
    assert any("a: connection dropped" in n and "retry next run" in n for n in notes)


def test_fit_windows_keeps_windows_inside_the_video():
    # real cases: F3GuK7d1jlo 5 Dec (32,751 s stream), 0ILzDd0o3AI 28 Nov (24,953 s, 5 chat windows)
    assert watcher.fit_windows([(32735.0, 32775.0)], 32751.0) == [(32711.0, 32751.0)]
    five = [(24980.0, 25050.0), (20320.0, 20370.0), (23990.0, 24040.0), (23357.0, 23397.0), (24545.0, 24585.0)]
    assert watcher.fit_windows(five, 24953.0) == [(20320.0, 20370.0), (23357.0, 23397.0), (23990.0, 24040.0),
                                                  (24545.0, 24585.0), (24883.0, 24953.0)]
    assert watcher.fit_windows([(100.0, 160.0)], 900.0) == [(100.0, 160.0)]           # inside: unchanged
    assert watcher.fit_windows([(950.0, 990.0)], 0.0) == [(950.0, 990.0)]              # duration unknown
    assert watcher.fit_windows([(870.0, 910.0), (890.0, 930.0)], 900.0) == [(860.0, 900.0)]  # same window once
    assert watcher.fit_windows([(10.0, 60.0)], 30.0) == [(0.0, 30.0)]                  # video shorter than it


def test_window_past_the_video_end_is_moved_inside_so_gemini_can_watch_it(monkeypatch, tmp_path):
    # 5 Dec: the only window of F3GuK7d1jlo (DashieGames, 32,751 s) was 32,735-32,775 s: Gemini answered
    # 400 "the file or media data is empty, corrupted, or malformed" in two runs (21 Nov JVXbhH7NRGw and
    # 28 Nov 0ILzDd0o3AI the same, windows starting after the video's end). Real client and error parsing.
    import io
    import json
    import urllib.error
    from lib import gemini

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    sent = []

    def google(req, timeout=None):
        parts = json.loads(req.data)["contents"][0]["parts"]
        wins = [(int(p["videoMetadata"]["startOffset"][:-1]), int(p["videoMetadata"]["endOffset"][:-1]))
                for p in parts if "videoMetadata" in p]
        sent.append(wins)
        if any(s > 32751 - 20 for s, _ in wins):      # (almost) none of the window is in the video
            err = json.dumps({"error": {"status": "INVALID_ARGUMENT", "message": "Unable to process input: "
                                        "the file or media data is empty, corrupted, or malformed."}}).encode()
            raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(err))
        answer = {"moments": [gm(start=22, end=38)]}
        return Resp(json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}}]}).encode())
    monkeypatch.setattr(gemini.urllib.request, "urlopen", google)
    gem = gemini.Gemini(["flash", "lite"], 10, "watcher", api_key="K",
                        usage=gemini.Usage(tmp_path / "u.json", now=NOW), sleep=lambda s: None)
    window = {**sig("F3GuK7d1jlo", 32735, 32775, 1, signal="comments"), "created_at": "2026-11-20T11:00:00Z"}
    jobs = watcher.pick_jobs([cand("F3GuK7d1jlo", kind="live_vod", dur="32751.0", status="watch_wait")],
                             [window], RULES)
    rows, wsig, wvid, notes = watcher.run(gem, jobs, set(), set(), RULES, 8, NOW)
    assert sent == [[(32711, 32751)]]                     # asked once, about the last 40 s of the video
    assert wvid == {"F3GuK7d1jlo": "watched"} and wsig == {"F3GuK7d1jlo-32735": "watched"}
    assert [(r["start_s"], r["end_s"]) for r in rows] == [(32733, 32749)]   # times map back correctly
