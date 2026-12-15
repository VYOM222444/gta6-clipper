import http.client
import io
import json
from datetime import datetime, timezone

import pytest

from lib import gemini


def usage(tmp_path, when=datetime(2026, 11, 20, 6, 0, tzinfo=timezone.utc)):
    return gemini.Usage(tmp_path / "u.json", now=when)


def ok_answer(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


def test_quota_day_is_pacific():
    # 06:00 UTC on Nov 20 is still Nov 19 in California
    assert gemini.quota_day(datetime(2026, 11, 20, 6, 0, tzinfo=timezone.utc)) == "2026-11-19"
    assert gemini.quota_day(datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)) == "2026-11-20"


def test_usage_persists_and_trims(tmp_path):
    u = usage(tmp_path)
    u.add("watcher", 2)
    assert gemini.Usage(tmp_path / "u.json", now=datetime(2026, 11, 20, 6, tzinfo=timezone.utc)).used("watcher") == 2
    data = {f"2026-10-{d:02d}": {"watcher": 1} for d in range(1, 21)}
    (tmp_path / "u.json").write_text(json.dumps(data))
    u2 = usage(tmp_path)
    u2.add("watcher")
    assert len(json.loads((tmp_path / "u.json").read_text())) == 14


def test_video_parts_windows():
    assert gemini.video_parts("U") == [{"fileData": {"fileUri": "U"}}]
    p = gemini.video_parts("U", [(10.4, 70)])
    assert p == [{"fileData": {"fileUri": "U"}, "videoMetadata": {"startOffset": "10s", "endOffset": "70s"}}]


def test_extract_json_handles_fences_and_blocks():
    assert gemini.extract_json(ok_answer({"a": 1})) == {"a": 1}
    fenced = {"candidates": [{"content": {"parts": [{"text": "```json\n{\"a\": 2}\n```"}]}}]}
    assert gemini.extract_json(fenced) == {"a": 2}
    with pytest.raises(gemini.GeminiError, match="SAFETY"):
        gemini.extract_json({"candidates": [{"finishReason": "SAFETY"}]})


def test_budget_counts_and_stops(tmp_path):
    calls = []

    def post(url, body, key):
        calls.append((url, body))
        return ok_answer({"moments": []})
    g = gemini.Gemini(["m1"], 2, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    g.generate_json([], "p", {})
    g.generate_json([], "p", {})
    with pytest.raises(gemini.BudgetReached):
        g.generate_json([], "p", {})
    assert len(calls) == 2 and g.usage.used("watcher") == 2
    assert "m1:generateContent" in calls[0][0]
    assert calls[0][1]["generationConfig"]["responseMimeType"] == "application/json"


def test_unknown_model_falls_through(tmp_path):
    def post(url, body, key):
        if "old-model" in url:
            raise gemini.ModelNotFound("404")
        return ok_answer({"ok": True})
    g = gemini.Gemini(["old-model", "new-model"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    answer, model = g.generate_json([], "p", {})
    assert answer == {"ok": True} and model == "new-model"
    assert g.models == ["new-model"]


def test_missing_key():
    with pytest.raises(gemini.GeminiError, match="GEMINI_API_KEY"):
        gemini.Gemini(["m"], 1, "w", api_key="")


def test_busy_retries_once_and_counts(tmp_path):
    attempts = []

    def post(url, body, key):
        attempts.append(1)
        if len(attempts) == 1:
            raise gemini.Transient("503 UNAVAILABLE")
        return ok_answer({"ok": 1})
    waits = []
    g = gemini.Gemini(["m"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=7, sleep=waits.append)
    assert g.generate_json([], "p", {})[0] == {"ok": 1}
    assert waits == [7] and g.usage.used("watcher") == 2


def test_busy_twice_raises(tmp_path):
    def post(url, body, key):
        raise gemini.Transient("503")
    g = gemini.Gemini(["m"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=0, sleep=lambda s: None)
    with pytest.raises(gemini.Transient):
        g.generate_json([], "p", {})


def test_busy_model_falls_back_and_is_not_counted(tmp_path):
    seen = []

    def post(url, body, key):
        seen.append(url)
        if "flash:" in url:
            raise gemini.Unavailable("503 UNAVAILABLE high demand")
        return ok_answer({"ok": 2})
    g = gemini.Gemini(["flash", "lite"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    answer, model = g.generate_json([], "p", {})
    assert answer == {"ok": 2} and model == "lite"
    assert g.usage.used("watcher") == 1 and g.calls_this_run == 1    # the 503 is refunded
    assert g.models == ["flash", "lite"]                             # busy != removed


def test_count_unavailable_counts_503s_like_google(tmp_path):
    # 4 Dec: Google's Flash-Lite "limit: 500" came when our Researcher counter said ~260, after ~70
    # Shorts got a 503 twice (29 Nov-3 Dec, without 503s, 350 calls never met the limit): Google counts
    # 503 answers. A caller with count_unavailable=True counts them too; the default still refunds them.
    n = []

    def post(url, body, key):
        n.append(url)
        if len(n) <= 2:
            raise gemini.Unavailable("503 UNAVAILABLE: This model is currently experiencing high demand.")
        return ok_answer({"ok": 1})
    g = gemini.Gemini(["lite"], 10, "researcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=0, sleep=lambda s: None, count_unavailable=True)
    with pytest.raises(gemini.Transient):
        g.generate_json([], "p", {})          # 503, second round 503: given up, both counted
    assert g.usage.used("researcher") == 2 and g.calls_this_run == 2
    assert g.generate_json([], "p", {})[0] == {"ok": 1}
    assert g.usage.used("researcher") == 3 and g.remaining() == 7
    n[:] = ["first"]                          # next request: one 503, then an answer
    plain = gemini.Gemini(["lite"], 10, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                          retry_wait=0, sleep=lambda s: None)
    assert plain.generate_json([], "p", {})[0] == {"ok": 1}
    assert len(n) == 3 and plain.usage.used("watcher") == 1   # Watcher / Decider: the 503 is refunded


def test_all_busy_waits_then_second_round(tmp_path):
    n = []

    def post(url, body, key):
        n.append(1)
        if len(n) <= 2:
            raise gemini.Unavailable("503")
        return ok_answer({"ok": 3})
    waits = []
    g = gemini.Gemini(["a", "b"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=30, sleep=waits.append)
    assert g.generate_json([], "p", {})[1] == "a"
    assert waits == [30] and g.usage.used("watcher") == 1


def test_per_minute_limit_waits_and_retries(tmp_path):
    n = []

    def post(url, body, key):
        n.append(1)
        if len(n) == 1:
            raise gemini.RateLimited("per minute", 32.0)
        return ok_answer({"ok": 4})
    waits = []
    g = gemini.Gemini(["a"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post, sleep=waits.append)
    assert g.generate_json([], "p", {})[0] == {"ok": 4}
    assert waits == [33.0] and g.usage.used("watcher") == 1


def test_429_kinds():
    msg = "Quota exceeded for metric: generate_content_free_tier_requests ... per minute limit ... Please retry in 32.04s."
    assert gemini.is_per_minute(msg) and gemini.retry_seconds(msg) == 32.04
    assert not gemini.is_per_minute("Quota exceeded: requests per day")


def test_pacing_spaces_requests(tmp_path):
    t = [0.0]
    waits = []

    def sleep(s):
        waits.append(round(s, 1))
        t[0] += s
    g = gemini.Gemini(["a"], 9, "w", api_key="K", usage=usage(tmp_path),
                      http_post=lambda *a: ok_answer({}), sleep=sleep, requests_per_minute=5,
                      clock=lambda: t[0])
    for _ in range(3):
        g.generate_json([], "p", {})
    assert waits == [12.0, 12.0]


def test_fallback_model_has_its_own_budget(tmp_path):
    def post(url, body, key):
        if "flash:" in url:
            raise gemini.Unavailable("503")
        return ok_answer({"ok": 1})
    g = gemini.Gemini(["flash", "lite"], 2, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      model_budgets={"lite": 3}, retry_wait=None)
    assert g.remaining() == 5
    for _ in range(3):
        assert g.generate_json([], "p", {})[1] == "lite"
    assert g.usage.used("watcher") == 0 and g.usage.used("watcher:lite") == 3
    assert g.remaining() == 2 and g.remaining("lite") == 0
    with pytest.raises(gemini.Unavailable):     # lite budget used, flash busy
        g.generate_json([], "p", {})


def test_http_403_means_gemini_cannot_open_the_video(monkeypatch):
    import io
    import urllib.error

    def forbidden(*a, **k):
        body = json.dumps({"error": {"status": "PERMISSION_DENIED",
                                     "message": "The caller does not have permission"}}).encode()
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(body))
    monkeypatch.setattr(gemini.urllib.request, "urlopen", forbidden)
    with pytest.raises(gemini.NotAccessible, match="PERMISSION_DENIED"):
        gemini._http_post("https://example.invalid/x", {}, "k")


def http_400(monkeypatch, message):
    import io
    import urllib.error

    def bad(*a, **k):
        body = json.dumps({"error": {"status": "INVALID_ARGUMENT", "message": message}}).encode()
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))
    monkeypatch.setattr(gemini.urllib.request, "urlopen", bad)


@pytest.mark.parametrize("message", [
    # 2 Dec, RUglDhbZ7S4 asked 1 min after its live chat ended (5 chat windows lost)
    "The YouTube video cannot be processed: no supported video format is available for it.",
    # 28 Nov, live VOD 0ILzDd0o3AI 4.5 h after its 403
    "The file or media data is empty, corrupted, or malformed.",
])
def test_http_400_video_not_processed_yet_means_gemini_cannot_open_it(monkeypatch, message):
    http_400(monkeypatch, message)
    with pytest.raises(gemini.NotAccessible, match="INVALID_ARGUMENT"):
        gemini._http_post("https://example.invalid/x", {}, "k")


def test_other_http_400_stays_a_plain_error(monkeypatch):
    # a bad request of ours (schema, offsets) is not "video not ready": no retries for a day
    http_400(monkeypatch, "Request contains an invalid argument.")
    with pytest.raises(gemini.GeminiError) as e:
        gemini._http_post("https://example.invalid/x", {}, "k")
    assert not isinstance(e.value, gemini.NotAccessible)


REFUSED = "403 PERMISSION_DENIED: The caller does not have permission"


def test_video_one_model_refuses_goes_to_the_next_model(tmp_path, capsys):
    # 30 Nov-14 Dec: all ~30 Watcher 403s came from Flash; Flash-Lite later opened 8 of the 9 videos Flash
    # refused (LDdxaVOHa-U: 7 ready moments on 14 Dec, after 2 refusals; -G3CZGKilpI after 6). The one never
    # sent to Flash-Lite (ixA3VH_vvzo, 11 refusals in 24 h) was lost. A 403 is that model's answer.
    calls = []

    def post(url, body, key):
        calls.append(url)
        if "flash:" in url:
            raise gemini.NotAccessible(REFUSED)
        return ok_answer({"moments": [1]})
    g = gemini.Gemini(["flash", "lite"], 15, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      model_budgets={"lite": 30})
    answer, model = g.generate_json(gemini.video_parts("https://www.youtube.com/watch?v=x"), "p", {})
    assert answer == {"moments": [1]} and model == "lite" and len(calls) == 2
    assert g.usage.used("watcher") == 1 and g.usage.used("watcher:lite") == 1   # the 403 still counts
    assert g.models == ["flash", "lite"]            # Flash stays: it opens other videos
    out = capsys.readouterr().out
    assert "flash may not open a video" in out
    g.generate_json(gemini.video_parts("https://www.youtube.com/watch?v=y"), "p", {})
    assert "may not open" not in capsys.readouterr().out    # noted once per model per run


def test_video_every_model_refuses_is_not_accessible(tmp_path):
    calls = []

    def post(url, body, key):
        calls.append(url)
        raise gemini.NotAccessible(REFUSED)
    g = gemini.Gemini(["m1", "m2"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    with pytest.raises(gemini.NotAccessible, match="PERMISSION_DENIED"):
        g.generate_json(gemini.video_parts("https://www.youtube.com/watch?v=x"), "p", {})
    assert len(calls) == 2                     # each model asked once
    single = gemini.Gemini(["lite"], 5, "researcher", api_key="K", usage=usage(tmp_path), http_post=post)
    with pytest.raises(gemini.NotAccessible):   # one model (the Researcher): same as before
        single.generate_json(gemini.video_parts("https://www.youtube.com/watch?v=x"), "p", {})
    assert len(calls) == 3


def test_refusing_model_is_not_asked_again_after_a_busy_wait(tmp_path):
    calls = []

    def post(url, body, key):
        calls.append(url.split("/models/")[1].split(":")[0])
        if "flash:" in url:
            raise gemini.NotAccessible(REFUSED)
        if len(calls) <= 2:
            raise gemini.Unavailable("503 UNAVAILABLE: high demand")
        return ok_answer({"ok": 1})
    waits = []
    g = gemini.Gemini(["flash", "lite"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=45, sleep=waits.append)
    assert g.generate_json(gemini.video_parts("u"), "p", {}) == ({"ok": 1}, "lite")
    assert calls == ["flash", "lite", "lite"] and waits == [45]
    assert g.usage.used("watcher") == 2              # Flash's 403 + Flash-Lite's answer (its 503 refunded)

    calls.clear()

    def lite_always_busy(url, body, key):
        calls.append(url)
        if "flash:" in url:
            raise gemini.NotAccessible(REFUSED)
        raise gemini.Unavailable("503 UNAVAILABLE")
    g2 = gemini.Gemini(["flash", "lite"], 5, "watcher", api_key="K", usage=usage(tmp_path),
                       http_post=lite_always_busy, retry_wait=0, sleep=lambda s: None)
    with pytest.raises(gemini.Transient):   # Flash-Lite only busy: retry the video later, it may open it
        g2.generate_json(gemini.video_parts("u"), "p", {})
    assert len(calls) == 3                  # Flash once, Flash-Lite in both rounds


def test_refused_and_no_budget_on_the_other_model_is_not_accessible(tmp_path):
    # Not BudgetReached: that would stop the whole Watcher run while Flash still has calls for other videos.
    def post(url, body, key):
        if "flash:" in url:
            raise gemini.NotAccessible(REFUSED)
        return ok_answer({"ok": 1})
    u = usage(tmp_path)
    u.add("watcher:lite", 30)
    g = gemini.Gemini(["flash", "lite"], 15, "watcher", api_key="K", usage=u, http_post=post,
                      model_budgets={"lite": 30})
    with pytest.raises(gemini.NotAccessible):
        g.generate_json(gemini.video_parts("u"), "p", {})
    assert g.remaining() == 14


def test_daily_quota_429_stops_that_model_for_the_rest_of_the_run(tmp_path):
    calls = []

    def post(url, body, key):
        calls.append(url)
        if "lite:" in url:
            raise gemini.BudgetReached("Gemini quota exhausted: 429 RESOURCE_EXHAUSTED: requests per day")
        return ok_answer({"ok": 1})
    g = gemini.Gemini(["lite"], 350, "researcher", api_key="K", usage=usage(tmp_path), http_post=post)
    with pytest.raises(gemini.BudgetReached):
        g.generate_json([], "p", {})
    assert g.remaining() == 0 and g.remaining("lite") == 0     # our counter says 349 left: Google knows better
    with pytest.raises(gemini.BudgetReached):
        g.generate_json([], "p", {})
    assert len(calls) == 1 and g.usage.used("researcher") == 1  # no second request to an exhausted model

    calls.clear()
    g2 = gemini.Gemini(["lite", "flash"], 5, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    assert g2.generate_json([], "p", {})[1] == "flash"
    assert g2.generate_json([], "p", {})[1] == "flash"
    assert [u.split("/")[-1] for u in calls] == ["lite:generateContent", "flash:generateContent",
                                                 "flash:generateContent"]
    assert g2.remaining("lite") == 0 and g2.remaining() == 2


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("exc", [
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    ConnectionResetError(104, "Connection reset by peer"),
    http.client.IncompleteRead(b"{"),
])
def test_dropped_connection_is_transient(monkeypatch, exc):
    # 29 Nov 14:52 UTC: Google closed the connection mid-answer and the raw RemoteDisconnected
    # (urllib doesn't wrap errors raised while reading the answer) crashed the whole Watcher run
    def drop(*a, **k):
        raise exc
    monkeypatch.setattr(gemini.urllib.request, "urlopen", drop)
    with pytest.raises(gemini.Transient, match="connection dropped"):
        gemini._http_post("https://example.invalid/x", {}, "k")


def test_network_error_is_transient_not_a_video_failure(monkeypatch):
    import urllib.error

    def refuse(*a, **k):
        raise urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
    monkeypatch.setattr(gemini.urllib.request, "urlopen", refuse)
    with pytest.raises(gemini.Transient, match="network error"):
        gemini._http_post("https://example.invalid/x", {}, "k")


def test_dropped_connection_falls_back_to_the_next_model(tmp_path, monkeypatch):
    seen = []

    def urlopen(req, timeout=None):
        seen.append(req.full_url.rsplit("/", 1)[-1])
        if "/flash:" in req.full_url:
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        return _Resp(json.dumps(ok_answer({"ok": 5})).encode())
    monkeypatch.setattr(gemini.urllib.request, "urlopen", urlopen)
    g = gemini.Gemini(["flash", "lite"], 5, "watcher", api_key="K", usage=usage(tmp_path))
    assert g.generate_json([], "p", {}) == ({"ok": 5}, "lite")
    assert seen == ["flash:generateContent", "lite:generateContent"]
    assert g.usage.used("watcher") == 2      # the dropped call may still count at Google: kept


def test_google_daily_429_is_logged_once_per_model(tmp_path, capsys):
    text = ("Gemini quota exhausted: 429 RESOURCE_EXHAUSTED: You exceeded your current quota, please "
            "check your plan and billing details. For more information on this error, head to: "
            "https://aistudio.google.com/docs/rate-limits.\n* Quota exceeded for metric: "
            "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: "
            "flash, description: Generate content requests per day limit exceeded on Free Tier.")

    def post(url, body, key):
        if "/flash:" in url:
            raise gemini.BudgetReached(text)
        return ok_answer({"ok": 6})
    g = gemini.Gemini(["flash", "lite"], 15, "watcher", api_key="K", usage=usage(tmp_path), http_post=post)
    assert g.generate_json([], "p", {})[1] == "lite"
    assert g.generate_json([], "p", {})[1] == "lite"
    out = capsys.readouterr().out
    assert out.count("Google answered 429") == 1
    assert "limit: 20, model: flash, description: Generate content requests per day" in out
    assert "billing" not in out


def test_quota_detail_without_metric_keeps_the_text():
    assert gemini.quota_detail("429 RESOURCE_EXHAUSTED:  too   many") == "429 RESOURCE_EXHAUSTED: too many"


DAILY_429 = ("You exceeded your current quota, please check your plan and billing details. For more "
             "information on this error, head to: https://aistudio.google.com/docs/rate-limits.\n* Quota "
             "exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, "
             "limit: 20, model: gemini-3.8-flash, description: Generate content requests per day limit "
             "exceeded on Free Tier. See https://aistudio.google.com/docs/")
BARE_429 = "Resource has been exhausted (e.g. check quota)."


def http_429(monkeypatch, message):
    import urllib.error

    def limited(*a, **k):
        body = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": message}}).encode()
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, io.BytesIO(body))
    monkeypatch.setattr(gemini.urllib.request, "urlopen", limited)


def test_bare_429_is_busy_not_the_daily_limit(monkeypatch):
    # 4 Dec 05:27 UTC: this bare answer ended the deep Researcher chain at 301/350 calls ("Gemini calls
    # left today: 0. No new run."), yet Flash-Lite served the Watcher at 07:07, the same Pacific day.
    http_429(monkeypatch, BARE_429)
    with pytest.raises(gemini.Busy) as e:
        gemini._http_post("https://example.invalid/x", {}, "k")
    assert isinstance(e.value, gemini.Transient) and not isinstance(e.value, gemini.BudgetReached)
    # Google's real daily answer (1 Dec, Flash) still ends that model's day
    http_429(monkeypatch, DAILY_429)
    with pytest.raises(gemini.BudgetReached):
        gemini._http_post("https://example.invalid/x", {}, "k")
    # and a per-minute answer still waits the time Google asks for
    http_429(monkeypatch, "Quota exceeded for metric: x, limit: 15, description: requests per minute. "
                          "Please retry in 12.5s.")
    with pytest.raises(gemini.RateLimited) as e:
        gemini._http_post("https://example.invalid/x", {}, "k")
    assert not isinstance(e.value, gemini.Busy) and e.value.wait == 12.5


def test_busy_429_waits_retries_and_keeps_the_model(tmp_path, capsys):
    n = []

    def post(url, body, key):
        n.append(url)
        if len(n) == 1:
            raise gemini.Busy(f"busy (429 without a quota named): 429 RESOURCE_EXHAUSTED: {BARE_429}", 30.0)
        return ok_answer({"ok": 8})
    waits = []
    g = gemini.Gemini(["lite"], 350, "researcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      sleep=waits.append)
    assert g.generate_json([], "p", {}) == ({"ok": 8}, "lite")
    assert waits == [31.0] and len(n) == 2
    assert g.usage.used("researcher") == 1 and g.remaining() == 349    # the busy answer is refunded
    assert g.generate_json([], "p", {})[0] == {"ok": 8}                # the model is still asked
    out = capsys.readouterr().out
    assert out.count("without naming a quota") == 1 and "Resource has been exhausted" in out


def test_busy_429_all_day_fails_the_request_but_never_ends_the_day(tmp_path):
    def post(url, body, key):
        raise gemini.Busy(f"busy (429 without a quota named): {BARE_429}", 30.0)
    g = gemini.Gemini(["lite"], 350, "researcher", api_key="K", usage=usage(tmp_path), http_post=post,
                      sleep=lambda s: None, retry_wait=45)
    with pytest.raises(gemini.Transient):      # Researcher: the Short is left for a later run
        g.generate_json([], "p", {})
    assert g.usage.used("researcher") == 0 and g.calls_this_run == 0
    assert g.remaining() == 350                # a deep run that analysed something may start the next one


def test_retry_waits_wait_out_a_long_busy_spike(tmp_path, capsys):
    # 7 Dec 13:29 UTC: Flash and Flash-Lite both answered 503 "high demand", the Decider waited once
    # (45 s) and the whole batch got the simple fallback text; the Watcher was served again ~30 min
    # later. A caller with one important request waits longer, one more round after each wait.
    n = []

    def post(url, body, key):
        n.append(url)
        if len(n) <= 6:                       # 3 rounds x 2 models busy
            raise gemini.Unavailable("503 UNAVAILABLE: This model is currently experiencing high demand.")
        return ok_answer({"ok": 9})
    waits = []
    g = gemini.Gemini(["flash", "lite"], 4, "decider", api_key="K", usage=usage(tmp_path), http_post=post,
                      retry_wait=45, retry_waits=[45, 120, 300, 600], sleep=waits.append)
    assert g.generate_json([], "p", {}) == ({"ok": 9}, "flash")
    assert waits == [45, 120, 300] and len(n) == 7
    assert g.usage.used("decider") == 1                      # the 503s are refunded
    assert capsys.readouterr().out.count("every Gemini model is busy") == 3

    def always_busy(url, body, key):
        raise gemini.Unavailable("503 UNAVAILABLE")
    waits.clear()
    g = gemini.Gemini(["flash", "lite"], 4, "decider", api_key="K", usage=usage(tmp_path),
                      http_post=always_busy, retry_waits=[45, 120, 300, 600], sleep=waits.append)
    with pytest.raises(gemini.Transient):     # still busy after ~18 min: the caller uses its fallback
        g.generate_json([], "p", {})
    assert waits == [45, 120, 300, 600]
