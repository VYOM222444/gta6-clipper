"""Small YouTube Data API v3 client with quota counting.

Costs (units): search.list = 100, videos/channels/playlistItems.list = 1 per call
(up to 50 ids per call). Every call is counted; a call that would go over the run's
budget raises QuotaExceeded *before* it is made.

The API key is never printed: errors show only the endpoint name and Google's message.
A dropped connection or no answer (NetworkError) is tried once more, and the retry is counted.
"""
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.googleapis.com/youtube/v3/"
ENV_VAR = "YOUTUBE_API_KEY"
COST = {"search": 100, "videos": 1, "channels": 1, "playlistItems": 1, "commentThreads": 1}
TIMEOUT = 30


class YouTubeError(Exception):
    pass


class QuotaExceeded(YouTubeError):
    pass


class NetworkError(YouTubeError):
    """No answer: the connection failed, was dropped while Google answered, or timed out."""


def _http_get(url):
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8"))
            err = body.get("error", {})
            reason = (err.get("errors") or [{}])[0].get("reason", "")
            msg = f"{e.code} {reason}: {err.get('message', '')}"
        except Exception:
            msg = str(e.code)
        raise YouTubeError(msg) from None
    except urllib.error.URLError as e:
        raise NetworkError(f"network error: {e.reason}") from None
    except TimeoutError:
        raise NetworkError(f"no answer within {TIMEOUT} s") from None
    except (OSError, http.client.HTTPException) as e:
        # YouTube closed the connection while answering (2 Dec 01:06 UTC: a raw RemoteDisconnected
        # crashed the Tracker's posts-stats step). urllib only wraps errors raised while SENDING.
        raise NetworkError(f"connection dropped ({type(e).__name__})") from None


def chunks(items, n=50):
    items = list(items)
    for i in range(0, len(items), n):
        yield items[i : i + n]


class YouTube:
    def __init__(self, api_key=None, budget_units=1000, http_get=_http_get, retry_wait=5):
        self.api_key = api_key if api_key is not None else os.environ.get(ENV_VAR, "")
        if not self.api_key:
            raise YouTubeError(
                f"Secret {ENV_VAR} is missing. Add it in GitHub: Settings > Secrets and "
                "variables > Actions."
            )
        self.budget = budget_units
        self.used = 0
        self._get = http_get
        self.retry_wait = retry_wait

    def _call(self, endpoint, params):
        cost = COST[endpoint]
        if self.used + cost > self.budget:
            raise QuotaExceeded(
                f"run budget reached ({self.used}/{self.budget} units); skipping {endpoint}"
            )
        query = dict(params, key=self.api_key)
        url = API + endpoint + "?" + urllib.parse.urlencode(query)
        self.used += cost  # Google charges even for failed calls
        try:
            return self._get(url)
        except NetworkError as e:
            if self.used + cost > self.budget:
                raise NetworkError(f"{endpoint}: {e}") from None
            print(f"note: YouTube {endpoint}: {e}; trying once more")
        except YouTubeError as e:
            raise YouTubeError(f"{endpoint}: {e}") from None
        time.sleep(self.retry_wait)
        self.used += cost
        try:
            return self._get(url)
        except NetworkError as e:
            raise NetworkError(f"{endpoint}: {e} (twice)") from None
        except YouTubeError as e:
            raise YouTubeError(f"{endpoint}: {e}") from None

    # --- endpoints -------------------------------------------------------------

    def search_video_ids(self, q, published_after, relevance_language=None,
                         event_type=None, order="viewCount", max_results=50,
                         published_before=None, duration=None):
        params = {
            "part": "id",
            "type": "video",
            "q": q,
            "order": order,
            "publishedAfter": published_after,
            "maxResults": max_results,
        }
        if relevance_language:
            params["relevanceLanguage"] = relevance_language
        if event_type:
            params["eventType"] = event_type
        if published_before:
            params["publishedBefore"] = published_before
        if duration:
            params["videoDuration"] = duration  # "short" = under 4 minutes
        data = self._call("search", params)
        return [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]

    def search_snippets(self, q, published_after, duration="short", order="viewCount", max_results=25):
        """Search with titles/descriptions in one call (same 100 units as an id search)."""
        data = self._call("search", {
            "part": "snippet", "type": "video", "q": q, "order": order,
            "publishedAfter": published_after, "maxResults": max_results,
            **({"videoDuration": duration} if duration else {}),
        })
        out = []
        for it in data.get("items", []):
            vid = it.get("id", {}).get("videoId")
            if vid:
                sn = it.get("snippet", {})
                out.append({"id": vid, "title": sn.get("title", ""), "description": sn.get("description", ""),
                            "channelId": sn.get("channelId", ""), "publishedAt": sn.get("publishedAt", "")})
        return out

    def videos(self, ids, parts="snippet,statistics,contentDetails,liveStreamingDetails"):
        out = []
        for batch in chunks(dict.fromkeys(ids)):
            data = self._call("videos", {"part": parts, "id": ",".join(batch), "maxResults": 50})
            out.extend(data.get("items", []))
        return out

    def channels(self, ids, parts="snippet,statistics"):
        out = []
        for batch in chunks(dict.fromkeys(ids)):
            data = self._call("channels", {"part": parts, "id": ",".join(batch), "maxResults": 50})
            out.extend(data.get("items", []))
        return out

    def top_comments(self, video_id, max_results=100):
        """Top-level comments by relevance: [(text, like_count)]. 1 unit.
        Returns [] when comments are disabled."""
        try:
            data = self._call("commentThreads", {
                "part": "snippet", "videoId": video_id, "order": "relevance",
                "maxResults": max_results, "textFormat": "plainText",
            })
        except YouTubeError as e:
            if "commentsDisabled" in str(e):
                return []
            raise
        out = []
        for it in data.get("items", []):
            sn = it["snippet"]["topLevelComment"]["snippet"]
            out.append((sn.get("textDisplay", ""), int(sn.get("likeCount", 0) or 0)))
        return out

    def channel_id_for_handle(self, handle):
        """'@handle' -> 'UC...' channel id, or '' if no such channel. 1 unit."""
        data = self._call("channels", {"part": "id", "forHandle": handle if handle.startswith("@") else "@" + handle})
        items = data.get("items", [])
        return items[0]["id"] if items else ""

    def recent_uploads(self, channel_id, max_results=10):
        """Latest uploads of a channel via its uploads playlist (UC... -> UU...)."""
        if not channel_id.startswith("UC"):
            return []
        data = self._call("playlistItems", {
            "part": "contentDetails",
            "playlistId": "UU" + channel_id[2:],
            "maxResults": max_results,
        })
        return [it["contentDetails"]["videoId"] for it in data.get("items", [])]
