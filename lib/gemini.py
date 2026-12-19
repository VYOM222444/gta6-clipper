"""Minimal Gemini API client for watching YouTube videos, with a daily call counter.

- Sends a public YouTube URL (optionally several time windows of it, via videoMetadata
  startOffset/endOffset) plus a prompt, and asks for JSON matching a schema.
- Counts every request in data/gemini_usage.json against the daily budget from
  config/settings.json. Gemini's free quota resets at midnight Pacific time, so the
  counter uses the Pacific date. The workflow commits the file after each run.
- Tries each model in the configured list; a 404 (unknown model name) drops it for the run,
  a 503 ("high demand") moves on to the next model for that request. If every model is
  busy, waits `retry_wait` seconds and tries the list once more. A caller with one important
  request (the Decider) passes `retry_waits` instead, e.g. [45, 120, 300, 600]: one more round
  after each wait, so a busy spike of ~15 min is waited out (7 Dec: the whole batch got the
  simple fallback text after one 45 s wait).
- Per-minute 429s are NOT counted against the daily budget; a per-minute 429 waits the time
  Google asks for (<= 60 s) and retries once. 503s are not counted either, EXCEPT for callers that
  pass count_unavailable=True (the Researcher): Google's daily free-tier request count includes
  503 answers (4 Dec: Flash-Lite's "limit: 500" came at our count of ~260, after ~70 Shorts got a
  503 twice; 29 Nov-3 Dec, with no 503s, the Researcher's 350 never met that limit). A big caller
  that refunds them uses up the pool it shares with the Watcher and the Decider.
  A daily 429 stops the run (BudgetReached). Only a 429 that names a quota ("Quota exceeded for
  metric: ..., limit: 500") is the daily limit; a bare "Resource has been exhausted (e.g. check
  quota)" is Google short of capacity (Busy): waited out and retried like a per-minute 429.
- A 403 means that MODEL may not open that video (private, members-only, a live stream whose
  recording YouTube hasn't published yet, or a video one model refuses and another opens). So is a 400
  saying the video has no playable copy yet (a stream's recording YouTube hasn't processed). The
  request goes on to the next model; only when every model refused is it NotAccessible. 30 Nov-14 Dec:
  every 403 came from Flash, and Flash-Lite opened 8 of the 9 videos Flash refused (the 9th, never sent
  to Flash-Lite, was lost after 11 refusals). A model that refused is not asked again in a retry round.
- Network trouble (connection refused or dropped mid-answer, no answer in time) is Transient:
  the request moves to the next model / is retried later; it never crashes the run.
- Requests are paced to `requests_per_minute` (free tier: 5/min for Flash), shared by all
  parallel threads.
- The API key is never printed.
"""
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.config import REPO_ROOT

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
ENV_VAR = "GEMINI_API_KEY"
USAGE_FILE = REPO_ROOT / "data" / "gemini_usage.json"
PACIFIC = ZoneInfo("America/Los_Angeles")


class GeminiError(Exception):
    pass


class BudgetReached(GeminiError):
    pass


class ModelNotFound(GeminiError):
    pass


class NotAccessible(GeminiError):
    """403: this model may not open this video right now (private / members-only, a live stream
    whose recording YouTube hasn't published yet, or a video only another model opens), or 400
    NOT_PROCESSED: the recording is published but YouTube hasn't processed it yet. Raised by
    generate_json only when every model refused (models don't all give the same answer: Flash
    refuses videos Flash-Lite opens)."""


# 400 answers that mean "this YouTube video has no playable copy (yet)", seen on live streams asked
# about minutes / hours after they ended: 2 Dec RUglDhbZ7S4 ("The YouTube video cannot be processed:
# no supported video format is available for it."). "The file or media data is empty, corrupted, or
# malformed." (21 Nov, 28 Nov, 5 Dec) turned out to be a Signals window past the video's end, which the
# Watcher now moves inside (watcher.fit_windows); it stays here so a real case still waits and retries.
# Any other 400 is a bad request of ours: a plain GeminiError.
NOT_PROCESSED = ("video cannot be processed", "no supported video format", "media data is empty")


def not_processed(msg):
    m = msg.lower()
    return any(p in m for p in NOT_PROCESSED)


class Transient(GeminiError):
    """Server busy (500/503) or no answer in time: worth retrying later."""


class Unavailable(Transient):
    """5xx: the request was not served (not counted against the daily budget)."""


class RateLimited(Transient):
    """Per-minute limit (429): wait `wait` seconds and try again."""

    def __init__(self, msg, wait=30.0):
        super().__init__(msg)
        self.wait = wait


class Busy(RateLimited):
    """429 that names no quota ("Resource has been exhausted (e.g. check quota)."): Google is short
    of capacity, not our daily limit. 4 Dec 05:27 UTC it ended the deep Researcher chain at 301/350
    calls as "daily quota used", yet Flash-Lite served the Watcher at 07:07, the same Pacific day."""


def quota_day(now=None):
    now = now or datetime.now(timezone.utc)
    return now.astimezone(PACIFIC).date().isoformat()


class Usage:
    """Daily request counter stored as {"YYYY-MM-DD": {"watcher": n, ...}}."""

    def __init__(self, path=USAGE_FILE, now=None):
        self.path = Path(path)
        self.day = quota_day(now)
        self._lock = threading.Lock()
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.data = {}

    def used(self, bucket):
        return int(self.data.get(self.day, {}).get(bucket, 0))

    def add(self, bucket, n=1):
        with self._lock:
            day = self.data.setdefault(self.day, {})
            day[bucket] = int(day.get(bucket, 0)) + n
            # keep only the last 14 days
            for d in sorted(self.data)[:-14]:
                del self.data[d]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _http_post(url, body, api_key, timeout=420):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8")).get("error", {})
            msg = f"{e.code} {err.get('status', '')}: {err.get('message', '')}"
        except Exception:
            msg = str(e.code)
        if e.code == 404:
            raise ModelNotFound(msg) from None
        if e.code == 403 or (e.code == 400 and not_processed(msg)):
            raise NotAccessible(msg) from None
        if e.code == 429:
            if is_per_minute(msg):
                raise RateLimited(f"per-minute limit: {msg[:160]}", retry_seconds(msg)) from None
            if not names_quota(msg):
                raise Busy(f"busy (429 without a quota named): {msg[:160]}", retry_seconds(msg)) from None
            raise BudgetReached(f"Gemini quota exhausted: {msg}") from None
        if e.code in (500, 502, 503, 504):
            raise Unavailable(msg) from None
        raise GeminiError(msg) from None
    except urllib.error.URLError as e:
        raise Transient(f"network error: {e.reason}") from None
    except (TimeoutError, socket.timeout):
        raise Transient(f"no answer within {timeout}s (video too long or Gemini busy)") from None
    except (OSError, http.client.HTTPException) as e:
        # Google dropped the connection while answering (29 Nov: RemoteDisconnected crashed a
        # Watcher run). urllib only wraps errors raised while SENDING, not while reading the answer.
        raise Transient(f"connection dropped ({type(e).__name__}) while Gemini was answering") from None


def is_per_minute(msg):
    m = msg.lower()
    return "per minute" in m or "perminute" in m or "per_minute" in m


def names_quota(msg):
    """Google's real quota answers name the quota ("You exceeded your current quota ... Quota
    exceeded for metric: ..., limit: 20, ... per day"); a bare "Resource has been exhausted (e.g.
    check quota)." names none."""
    m = msg.lower()
    return "quota exceeded" in m or "exceeded your current quota" in m or "limit:" in m


def quota_detail(msg, limit=220):
    """The informative part of Google's 429 text ("limit: 20, model: ..., description: ... per day
    ..."), without the boilerplate about billing that comes first."""
    m = re.search(r"Quota exceeded for metric:\s*(.*)", msg, re.S)
    text = m.group(1) if m else msg
    return " ".join(text.split())[:limit]


def retry_seconds(msg, default=30.0):
    m = re.search(r"retry in ([0-9.]+)s", msg)
    return float(m.group(1)) if m else default


def video_parts(url, windows=None):
    """One part per window ([(start_s, end_s)]), or the whole video if no windows."""
    if not windows:
        return [{"fileData": {"fileUri": url}}]
    return [{"fileData": {"fileUri": url},
             "videoMetadata": {"startOffset": f"{int(s)}s", "endOffset": f"{int(e)}s"}}
            for s, e in windows]


def extract_json(resp):
    try:
        parts = resp["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts)
    except (KeyError, IndexError, TypeError):
        reason = (resp.get("promptFeedback") or {}).get("blockReason") or \
            ((resp.get("candidates") or [{}])[0].get("finishReason"))
        raise GeminiError(f"empty answer ({reason})") from None
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("\n") + 1:] if "\n" in text else text
    try:
        return json.loads(text)
    except ValueError:
        raise GeminiError("answer was not valid JSON") from None


class Gemini:
    def __init__(self, models, daily_budget, bucket, api_key=None, usage=None,
                 http_post=_http_post, retry_wait=30, sleep=time.sleep,
                 requests_per_minute=None, clock=time.monotonic, model_budgets=None,
                 count_unavailable=False, retry_waits=None):
        self.api_key = api_key if api_key is not None else os.environ.get(ENV_VAR, "")
        if not self.api_key:
            raise GeminiError(
                f"Secret {ENV_VAR} is missing. Add it in GitHub: Settings > Secrets and "
                "variables > Actions."
            )
        self.models = list(models)
        self.budget = daily_budget
        self.bucket = bucket
        # models with their own daily budget (e.g. Flash-Lite fallback): {model: budget}
        self.model_budgets = dict(model_budgets or {})
        self.usage = usage or Usage()
        self._post = http_post
        self.calls_this_run = 0
        # models Google answered "daily quota exhausted" (429) this run: no more requests to them,
        # and they count as 0 calls left (our own counter can be lower than Google's)
        self._exhausted = set()
        self._busy_noted = set()   # models whose bare 429 ("busy") is already in the log this run
        self._refused_noted = set()   # models whose 403 ("may not open this video") is in the log this run
        # count 503 answers as calls (Google does): for the Researcher, whose hundreds of calls a day
        # share Flash-Lite's free daily limit with the Watcher's fallback and the Decider
        self.count_unavailable = count_unavailable
        self.retry_wait = retry_wait
        # seconds to wait before each extra round when every model is busy (overrides retry_wait)
        self.retry_waits = [float(w) for w in retry_waits] if retry_waits else None
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._pace_lock = threading.Lock()
        self._interval = 60.0 / requests_per_minute if requests_per_minute else 0.0
        self._next_ok = 0.0

    def _bucket_of(self, model):
        if model in self.model_budgets:
            return f"{self.bucket}:{model}", self.model_budgets[model]
        return self.bucket, self.budget

    def remaining(self, model=None):
        """Calls left today: for one model, or in total over the configured models."""
        if model is not None:
            if model in self._exhausted:
                return 0
            b, budget = self._bucket_of(model)
            return max(budget - self.usage.used(b), 0)
        seen, total = set(), 0
        for m in self.models or [None]:
            if m in self._exhausted:
                continue
            b, budget = self._bucket_of(m) if m else (self.bucket, self.budget)
            if b not in seen:
                seen.add(b)
                total += max(budget - self.usage.used(b), 0)
        return total

    def generate_json(self, parts, prompt, schema, temperature=0.4, media_resolution="MEDIA_RESOLUTION_LOW"):
        """Answer from the first model that serves the request. If all are busy, wait
        `retry_wait` s and go through the list once more (unless retry_wait is None), or with
        `retry_waits`, one more round after each of those waits. A model that refused the video
        (NotAccessible) is not asked again in a later round; NotAccessible only when all refused."""
        if self.retry_waits is not None:
            waits = list(self.retry_waits)
        else:
            waits = [] if self.retry_wait is None else [self.retry_wait]
        last = None
        refused = {}   # model -> its NotAccessible answer for this request
        for r in range(len(waits) + 1):
            if r:
                if self.retry_waits is not None:   # one important request: say why the run waits
                    print(f"note: every Gemini model is busy ({str(last)[:90]}); waiting "
                          f"{waits[r - 1]:.0f} s, then trying again ({r} of {len(waits)})", flush=True)
                self._sleep(waits[r - 1])
            try:
                return self._try_models(parts, prompt, schema, temperature, media_resolution, refused)
            except Transient as e:
                last = e
        raise last

    def _try_models(self, parts, prompt, schema, temperature, media_resolution="MEDIA_RESOLUTION_LOW",
                    refused=None):
        refused = {} if refused is None else refused
        body = {
            "contents": [{"role": "user", "parts": list(parts) + [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": schema, "temperature": temperature},
        }
        if parts and media_resolution:  # video input: fewer tokens per frame -> faster answers, less quota
            body["generationConfig"]["mediaResolution"] = media_resolution   # (images with text: MEDIUM)
        last, busy = None, None
        for model in list(self.models):
            if model in refused:
                continue  # it refused this video earlier in this request: it would answer the same
            try:
                return self._one(model, body), model
            except ModelNotFound as e:
                last = e
                print(f"note: model {model} not found, trying the next one")
                with self._lock:
                    if model in self.models:
                        self.models.remove(model)
            except BudgetReached as e:
                last = e  # this model's daily budget is used: try the next model
            except NotAccessible as e:
                refused[model] = e  # this model may not open the video: another one may (14 Dec)
                self._note_refusal(model, e)
            except Transient as e:
                last = busy = e  # busy: try the next model for this request
        if busy is not None:
            raise busy  # at least one model was only busy: worth retrying later
        if refused:
            # every model that could be asked refused (any other one had no budget left / no such model)
            raise list(refused.values())[-1]
        if isinstance(last, BudgetReached):
            raise last
        raise GeminiError(f"no configured model worked ({last}). Update gemini models in "
                          "config/settings.json")

    def _note_refusal(self, model, err):
        """Once per model per run in the log, so a health check sees which model refuses videos."""
        with self._lock:
            first = model not in self._refused_noted
            self._refused_noted.add(model)
        if first and len(self.models) > 1:
            print(f"note: {model} may not open a video ({str(err)[:70]}); the other model(s) are asked "
                  "too (a video waits only when every model refuses)", flush=True)

    def _one(self, model, body):
        for attempt in (0, 1):
            self._pace()
            self._take_slot(model)
            try:
                return extract_json(self._post(API.format(model=model), body, self.api_key))
            except RateLimited as e:
                self._refund(model)
                if isinstance(e, Busy):
                    with self._lock:
                        first = model not in self._busy_noted
                        self._busy_noted.add(model)
                    if first:
                        print(f"note: {model}: Google answered 429 without naming a quota "
                              f"({quota_detail(str(e), 120)}): busy, not the daily limit; waiting and "
                              "retrying", flush=True)
                if attempt:
                    raise
                self._sleep(min(e.wait, 60) + 1)
            except Unavailable:
                if not self.count_unavailable:
                    self._refund(model)
                raise
            except ModelNotFound:
                self._refund(model)
                raise
            except BudgetReached as e:  # Google's daily limit: stop sending this model requests this run
                with self._lock:
                    first = model not in self._exhausted
                    self._exhausted.add(model)
                if first:  # in the log, so a health check can see Google's own limit and wording
                    print(f"note: {model}: Google answered 429 ({quota_detail(str(e))}); "
                          "no more requests to it this run", flush=True)
                raise

    def _pace(self):
        if not self._interval:
            return
        with self._pace_lock:
            now = self._clock()
            wait = self._next_ok - now
            if wait > 0:
                self._sleep(wait)
            self._next_ok = max(now, self._next_ok) + self._interval

    def _take_slot(self, model=None):
        b, budget = self._bucket_of(model)
        with self._lock:
            if model in self._exhausted:
                raise BudgetReached(f"Google's daily Gemini quota for {model} is used up (429 earlier this run)")
            if self.usage.used(b) >= budget:
                raise BudgetReached(f"daily Gemini budget used for {model or b} "
                                    f"({self.usage.used(b)}/{budget})")
            self.usage.add(b)  # count before sending: a timeout may still count
            self.calls_this_run += 1

    def _refund(self, model=None):
        b, _ = self._bucket_of(model)
        with self._lock:
            self.usage.add(b, -1)
            self.calls_this_run -= 1
