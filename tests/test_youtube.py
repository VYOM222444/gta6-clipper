import http.client
import json
import urllib.error

import pytest

from lib import youtube
from lib.youtube import NetworkError, QuotaExceeded, YouTube, YouTubeError, chunks


def fake_get(responses):
    calls = []

    def get(url):
        calls.append(url)
        return responses.pop(0)
    return get, calls


def test_missing_key_is_clear():
    with pytest.raises(YouTubeError, match="YOUTUBE_API_KEY"):
        YouTube(api_key="")


def test_search_counts_100_units_and_parses_ids():
    get, calls = fake_get([{"items": [{"id": {"videoId": "a"}}, {"id": {"kind": "x"}}]}])
    yt = YouTube(api_key="k", budget_units=1000, http_get=get)
    assert yt.search_video_ids("GTA 6", "2026-11-14T00:00:00Z", "hi", "completed") == ["a"]
    assert yt.used == 100
    assert "relevanceLanguage=hi" in calls[0] and "eventType=completed" in calls[0]


def test_budget_stops_before_call():
    get, calls = fake_get([])
    yt = YouTube(api_key="k", budget_units=150, http_get=get)
    yt.used = 100
    with pytest.raises(QuotaExceeded):
        yt.search_video_ids("x", "2026-01-01T00:00:00Z")
    assert calls == []


def test_videos_batches_of_50_cost_1_each():
    get, calls = fake_get([{"items": []}, {"items": []}, {"items": []}])
    yt = YouTube(api_key="k", budget_units=100, http_get=get)
    yt.videos([f"v{i}" for i in range(120)])
    assert yt.used == 3 and len(calls) == 3


def test_error_hides_key():
    def boom(url):
        raise YouTubeError("403 quotaExceeded: The request cannot be completed")
    yt = YouTube(api_key="SECRET123", budget_units=500, http_get=boom)
    with pytest.raises(YouTubeError) as e:
        yt.channels(["UCx"])
    assert "SECRET123" not in str(e.value)
    assert "channels" in str(e.value)


def test_recent_uploads_uses_uploads_playlist():
    get, calls = fake_get([{"items": [{"contentDetails": {"videoId": "z"}}]}])
    yt = YouTube(api_key="k", budget_units=10, http_get=get)
    assert yt.recent_uploads("UCabc") == ["z"]
    assert "playlistId=UUabc" in calls[0]
    assert yt.recent_uploads("bad") == []


def test_chunks():
    assert [len(c) for c in chunks(range(101), 50)] == [50, 50, 1]


@pytest.mark.parametrize("exc", [
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    ConnectionResetError(104, "Connection reset by peer"),
    http.client.IncompleteRead(b"{"),
    TimeoutError("The read operation timed out"),
    urllib.error.URLError("[Errno -3] Temporary failure in name resolution"),
])
def test_no_answer_is_a_network_error_not_a_crash(monkeypatch, exc):
    # 2 Dec 01:06 UTC: YouTube closed the connection while answering channels?forHandle= and the raw
    # RemoteDisconnected (urllib only wraps errors raised while SENDING) crashed the Tracker's
    # posts-stats step; the snapshot commit after it was skipped.
    def drop(*a, **k):
        raise exc
    monkeypatch.setattr(youtube.urllib.request, "urlopen", drop)
    with pytest.raises(NetworkError) as e:
        youtube._http_get("https://example.invalid/youtube/v3/channels?key=SECRET123")
    assert isinstance(e.value, YouTubeError) and "SECRET123" not in str(e.value)


def flaky(answers):
    calls = []

    def get(url):
        calls.append(url)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return get, calls


def test_dropped_connection_is_tried_once_more_and_counted(capsys):
    get, calls = flaky([NetworkError("connection dropped (RemoteDisconnected)"), {"items": [{"id": "UCx"}]}])
    yt = YouTube(api_key="SECRET123", budget_units=10, http_get=get, retry_wait=0)
    assert yt.channel_id_for_handle("@wastedagainclips") == "UCx"
    assert len(calls) == 2 and yt.used == 2
    out = capsys.readouterr().out
    assert "channels" in out and "once more" in out and "SECRET123" not in out


def test_dropped_twice_raises_with_the_endpoint_and_no_key():
    get, calls = flaky([NetworkError("connection dropped (RemoteDisconnected)")] * 2)
    yt = YouTube(api_key="SECRET123", budget_units=10, http_get=get, retry_wait=0)
    with pytest.raises(NetworkError) as e:
        yt.channels(["UCx"])
    assert "channels" in str(e.value) and "SECRET123" not in str(e.value)
    assert len(calls) == 2 and yt.used == 2


def test_no_retry_when_the_budget_has_no_room_or_google_said_no():
    get, calls = flaky([NetworkError("connection dropped (RemoteDisconnected)")])
    yt = YouTube(api_key="k", budget_units=100, http_get=get, retry_wait=0)
    with pytest.raises(NetworkError):
        yt.search_video_ids("GTA 6", "2026-12-01T00:00:00Z")    # 100 units: a retry would go over
    assert len(calls) == 1 and yt.used == 100
    get, calls = flaky([YouTubeError("403 quotaExceeded: The request cannot be completed")])
    yt = YouTube(api_key="k", budget_units=10, http_get=get, retry_wait=0)
    with pytest.raises(YouTubeError, match="quotaExceeded"):
        yt.channels(["UCx"])
    assert len(calls) == 1
