"""Watcher: Gemini checks the most promising windows and returns exact, clip-ready moments.

Jobs, best first:
  1. videos with Signals windows (Moments rows source=signal, gate_status=pending):
     one Gemini call per video, up to `watcher.max_windows_per_call` windows
  2. long videos up to `watcher.whole_video_max_seconds` with no signals: watched whole
Gemini busy (503/timeout): the video is retried once next run (status watch_retry), then
it becomes watch_failed so it can't burn the daily budget.
Gemini may not open the video (403, e.g. a live stream whose recording YouTube hasn't published
yet: live mode starts Signals the minute the chat ends; or 400 "no supported video format": the
recording is out but not processed yet): first the next model is asked (Flash refuses videos
Flash-Lite opens, lib/gemini); only when every model refused: status watch_wait, the Signals windows
stay pending and are tried again every run until `not_ready_retry_hours` after they were found,
then watch_failed (a private or members-only video never opens). A normal upload (kind long /
short: no recording to wait for) gets one more try, then watch_failed.
Each call returns moments (exact start/end, what happens, content type, quality 1-10,
standalone?, promo?, hook idea). A basic gate marks each one ready or rejected_*.
Output -> `Moments` (source=watcher). Signal rows become gate_status=watched and the
candidate's status becomes watched. Daily call budget: config/settings.json -> gemini.watcher.

Run:  python -m agents.watcher   (needs GEMINI_API_KEY, GOOGLE_SERVICE_ACCOUNT_JSON)
"""
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from agents.scout import title_ok
from lib import sheets
from lib import examples, skills
from lib import style as clip_style
from lib.config import load_blocklist, load_rules, load_settings
from lib.gemini import BudgetReached, Gemini, GeminiError, NotAccessible, Transient, video_parts
from lib.schema import TABS

TAB = "Moments"
CONTENT_TYPES = ["chaos", "reaction", "news", "secret", "tip"]
SKIP_STATUS = {"blocked_leak", "blocked", "watched", "watch_failed"}
NO_SIGNAL_JOBS = {"blocked_leak", "blocked", "watch_failed"}

SCHEMA = {
    "type": "OBJECT",
    "properties": {"moments": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "segment": {"type": "INTEGER"},
            "start": {"type": "NUMBER"},
            "end": {"type": "NUMBER"},
            "what_happens": {"type": "STRING"},
            "content_type": {"type": "STRING", "enum": CONTENT_TYPES},
            "style_tags": {"type": "ARRAY", "items": {"type": "STRING"}},
            "quality": {"type": "INTEGER"},
            "standalone": {"type": "BOOLEAN"},
            "has_promo": {"type": "BOOLEAN"},
            "hook_idea": {"type": "STRING"},
            "trick_fit": {"type": "INTEGER"},
            "fit_note": {"type": "STRING"},
            # Kallaway checklist (29 Nov), 1-10 each
            "subject_fast": {"type": "INTEGER"},
            "surprise": {"type": "INTEGER"},
            "payoff_fast": {"type": "INTEGER"},
            "works_muted": {"type": "INTEGER"},
            "emotion": {"type": "INTEGER"},
            "clean_end": {"type": "INTEGER"},
            # story rules (8 Dec, from the style-short skill's story guide), 1-10 each
            "hook_strange": {"type": "INTEGER"},
            "stakes": {"type": "INTEGER"},
            "escalation": {"type": "INTEGER"},
            "turn": {"type": "INTEGER"},
            "promise_paid": {"type": "INTEGER"},
            "shows_not_tells": {"type": "INTEGER"},
            # fit with the ref8 editing style (8 Dec, reverse-video teardown of 16 reference Shorts), 1-10 each
            "face_reaction": {"type": "INTEGER"},
            "talking": {"type": "INTEGER"},
            "clear_target": {"type": "INTEGER"},
            # warnings only (owner: nothing is rejected for these), shown in the sheet
            "is_cutscene": {"type": "BOOLEAN"},
            "gta_on_screen": {"type": "BOOLEAN"},
            "gore_or_sexual": {"type": "BOOLEAN"},
            "spoiler": {"type": "BOOLEAN"},
            # sticker pop-ups (2 Dec, owner): up to 3, timed like start/end; the Renderer uses them only
            # when the 'stickers' skill is on
            "hook_emoji": {"type": "STRING"},
            "logo": {"type": "STRING", "enum": ["full", "vi", "none"]},
            "stickers": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                "at": {"type": "NUMBER"},
                "kind": {"type": "STRING", "enum": ["label", "question", "arrow"]},
                "text": {"type": "STRING"},
                "x": {"type": "NUMBER"},
                "y": {"type": "NUMBER"},
            }, "required": ["at", "kind"]}},
        },
        "required": ["segment", "start", "end", "what_happens", "content_type",
                     "quality", "standalone", "has_promo"],
    }}},
    "required": ["moments"],
}


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def fmt_time(s):
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# --- choosing work -------------------------------------------------------------------------

def fit_windows(windows, duration):
    """Keep every Signals window inside the video. Gemini answers 400 "the file or media data is
    empty, corrupted, or malformed" when a window starts after (or just before) the video's end, and
    with several windows in one call the whole call fails: 21 Nov JVXbhH7NRGw (window 45 s after the
    end of a 13,019 s video), 28 Nov 0ILzDd0o3AI (1 of its 5 chat windows started 27 s after the end:
    all 5 lost), 5 Dec F3GuK7d1jlo (32,735-32,775 s on a 32,751 s stream, asked twice). Chat bins
    count from the broadcast start and comment timestamps can point at a stream's last seconds, so a
    window can run past the recording's end; windows that end a few seconds past it but start well
    inside always worked. A window running past the end is moved back to end at the end, keeping its
    length (at most the whole video); duplicates are dropped. Unknown duration (0): unchanged."""
    out = []
    for s, e in sorted(windows):
        if duration > 0 and e > duration:
            length = min(e - s, duration)
            s, e = max(duration - length, 0.0), duration
        if (s, e) not in out:
            out.append((s, e))
    return sorted(out)


def pick_jobs(candidates, moments, rules):
    w, sc = rules["watcher"], rules["scout"]
    cand = {}
    for c in candidates:
        cand.setdefault(str(c.get("video_id", "")), c)

    by_video = {}
    for m in moments:
        if m.get("source") == "signal" and m.get("gate_status") == "pending":
            by_video.setdefault(str(m["video_id"]), []).append(m)

    jobs = []
    for vid, rows in by_video.items():
        c = cand.get(vid)
        if not c or c.get("status") in NO_SIGNAL_JOBS or not title_ok(c.get("title", ""), sc):
            continue
        rows.sort(key=lambda r: _f(r.get("strength")), reverse=True)
        rows = rows[: w["max_windows_per_call"]]
        prio = _f(rows[0].get("strength")) * (1 + math.log10(1 + _f(c.get("score"))))
        jobs.append({"candidate": c, "signal_rows": rows, "priority": prio,
                     "windows": fit_windows([(_f(r["start_s"]), _f(r["end_s"])) for r in rows],
                                            _f(c.get("duration_s")))})
    jobs.sort(key=lambda j: j["priority"], reverse=True)

    whole = []
    for vid, c in cand.items():
        if vid in by_video or c.get("status") in SKIP_STATUS:
            continue
        if c.get("kind") != "long" or not (0 < _f(c.get("duration_s")) <= w["whole_video_max_seconds"]):
            continue
        if not title_ok(c.get("title", ""), sc):
            continue
        whole.append({"candidate": c, "signal_rows": [], "windows": [],
                      "priority": _f(c.get("score"))})
    whole.sort(key=lambda j: j["priority"], reverse=True)
    return jobs + whole


# --- prompt + parsing ---------------------------------------------------------------------------

STORY_TEXT = """Score each moment 1-10 on the story rules every good Short follows (be strict):
- `hook_strange`: the first second shows something strange and specific already happening on screen (a car
  on a roof, a cop doing something absurd); that holds viewers better than a question or a slow start
- `stakes`: something to win or lose is visible (money, wanted stars, a chase, a life, a bet)
- `escalation`: it gets bigger or worse before the surprise, instead of staying flat
- `turn`: the surprise / fail / twist lands late, about two thirds in or later, and changes everything
- `promise_paid`: whatever the opening promises is paid off ON SCREEN before the clip ends
- `shows_not_tells`: the moment is understood by watching it; it does not need someone explaining context
Score each moment 1-10 on how well it suits our editing style (measured on 16 viral streamer-clip Shorts:
facecam on top, one-word captions, red flash on reactions, red circle on the key thing):
- `face_reaction`: a streamer's face is on screen and visibly reacts (scream, shock, laugh) early in the clip
- `talking`: someone talks for most of the clip (the references talk almost non-stop); silence scores low
- `clear_target`: there is one clear thing on screen worth pointing a circle or arrow at
"""


def build_prompt(c, windows, rules):
    w, hook = rules["watcher"], rules["hook"]
    lengths = ", ".join(f"{t} {lo}-{hi} s" for t, (lo, hi) in rules.get("clip_length_seconds", {}).items())
    if windows:
        segs = "\n".join(f"  segment {i}: {fmt_time(s)}-{fmt_time(e)} of the original video "
                         f"({int(e - s)} s long)" for i, (s, e) in enumerate(windows))
        where = (f"You are shown {len(windows)} short segments of this video, in order:\n{segs}\n"
                 "For each moment give `segment` (its number) and `start`/`end` in seconds "
                 "counted from the START OF THAT SEGMENT.")
    else:
        where = ("You are shown the whole video. Use `segment` 0 and give `start`/`end` in "
                 "seconds from the start of the video.")
    shape = (f"Winning GTA 6 Shorts right now follow this story shape: {rules['structure_line']}.\n"
             "Kallaway's structure above comes first; use this shape only to fine-tune within it.\n"
             if rules.get("structure_line") else "")
    tricks = skills.fit_line(rules.get("viral_tricks"))
    fit = (f"The editing tricks going viral right now (we add them when editing):\n{tricks}\n"
           "`trick_fit` 1-10: how well the moment suits these tricks (10 = perfect for all of them). "
           "`fit_note`: a few words on which trick fits and why. Rate `quality` only on how good the "
           "moment itself is, never on the tricks: always pick the best moments first.\n"
           if tricks else "")
    return f"""You pick moments from GTA 6 videos to turn into vertical Shorts (YouTube Shorts / Instagram Reels).
Video title: "{c.get('title', '')}" by {c.get('channel_title', '')}.

{where}

Return up to 5 of the best clip-worthy moments, best first. A good moment:
- stands on its own with no context from the rest of the video (`standalone`)
- has its payoff (funny, shocking, impressive, hype) within the first {hook['payoff_by_second']} seconds of the clip
- has the right length for its content type ({lengths}); start right before the action, end right after the payoff (no dead air)
- shows clear emotion: laughter, shock, rage, hype or "wow"
- has contrast: what you expect vs what actually happens

Cut every clip to Kallaway's Short structure (choose `start` and `end` for it):
1. HOOK (0-2 s): start on the frame where it is already clear who or what the clip is about and something
   is happening (the streamer reacting, the car already moving, the NPC already in shot). Up to 3 s of
   setup is allowed only when the joke needs it AND the subject is on screen during it ("watch this"
   before a stunt). Never start on walking around, loading, menus, or talk that only sets things up.
2. LOCK-IN (2-10 s): what the opening suggests is visibly happening or building; no bait and switch.
3. PAYOFF: the funniest / most shocking / most impressive beat, by {hook['payoff_by_second']} s.
4. END: cut right after the payoff and the reaction to it. Never include the next scene, a transition,
   a new topic, or the streamer moving on.
One idea per clip: if a stretch holds two separate moments, return them as two moments (they may sit
right next to each other; they must not overlap).
{shape}{fit}Set `has_promo` true if the moment contains a sponsor read, ad, merch or channel promo.
`quality` 1-10: how likely this is to go viral as a Short (be strict; 8+ only for genuinely great moments).
`content_type`: chaos (gameplay mayhem), reaction (streamer reacting), news (announcements/updates), secret (hidden detail/easter egg), tip (how-to).
`style_tags`: 1-4 short tags like "police chase", "funny fail", "streamer scream", "car crash".
`hook_idea`: on-screen hook text, max {hook['max_words']} words, works with sound off.
`what_happens`: one plain sentence.
Score each moment 1-10 on what a Short must contain (Kallaway's checklist; be strict):
- `subject_fast`: in the first 1-2 s you instantly see who or what it is about (a streamer's face, the car, the NPC); no slow build-up
- `surprise`: contrast between what you expect and what happens; something unexpected
- `payoff_fast`: the thing the start promises actually happens, within the first 5-10 s
- `works_muted`: the story is clear with the sound off (visible action, or clear speech we can caption)
- `emotion`: strong laugh, shock, rage or awe; the kind of clip people send to a friend
- `clean_end`: the moment ends right after the payoff, nothing from the next scene inside the clip
{STORY_TEXT}Cut to the references' rhythm: their first action lands within a quarter second, so start ON the action;
end on the payoff or the reaction to it, never on the streamer moving on.
Flags (true/false): `is_cutscene` (a scripted story cutscene, not the player playing), `gta_on_screen`
(GTA 6 footage is on screen for most of the clip), `gore_or_sexual` (gore, or a sexualised focus on a body),
`spoiler` (reveals story events or the ending).
Pop-up stickers like top GTA 6 Shorts use (0-3 per moment, only where they really add something):
`stickers`: each has `at` (seconds, timed exactly like `start`/`end`, inside the moment), `kind` and:
- label: a short bold pill on a key beat, 1-4 words, may end with ONE fitting emoji, e.g. "13 Years??",
  "Glitch Machine", "Zameen ke Andar 😭"; if the speech is Hindi write it in Hinglish (Roman letters)
- question: a big "?" when something confusing or "wait, what?" happens (no text)
- arrow: points at one specific thing the viewer must notice (no text)
`x`, `y`: where that thing is on the frame (0-1 from the left / top), for every kind.
`logo`: show the GTA VI logo popping in at the start? "full" (the whole "grand theft auto VI" logo: news,
tips, secrets, comparisons), "vi" (just the big "VI": chaos, reactions, gameplay), or "none" when it
wouldn't fit (most moments that are already clearly GTA 6 need none).
`hook_emoji`: ONE emoji that fits the hook text (e.g. 🤯 😂 😭 💀 🔥), or "".
If nothing is worth clipping, return an empty list."""


def to_absolute(m, windows):
    """Convert a returned moment to absolute (start, end) seconds in the original video."""
    s, e = _f(m.get("start")), _f(m.get("end"))
    if not windows:
        return s, e
    i = int(m.get("segment", 0))
    if not 0 <= i < len(windows):
        return None
    ws, we = windows[i]
    seg_len = we - ws
    if s > seg_len + 5 and ws - 5 <= s <= we + 5:  # model answered in absolute time
        return s, e
    return ws + s, ws + e


def stickers_json(m, windows, start, end, limit=3):
    """The moment's stickers with times in seconds of the ORIGINAL video (like start_s), inside the
    clip, max `limit` -> JSON for Moments.stickers ('' when none)."""
    out = []
    for st in (m.get("stickers") or [])[:6]:
        if not isinstance(st, dict) or st.get("kind") not in ("label", "question", "arrow"):
            continue
        span = to_absolute({"segment": m.get("segment", 0), "start": st.get("at"), "end": st.get("at")}, windows)
        if not span or not start <= span[0] <= end:
            continue
        if st["kind"] == "label" and not str(st.get("text") or "").strip():
            continue
        out.append({"t": round(span[0], 1), "kind": st["kind"], "text": str(st.get("text") or "").strip()[:40],
                    "x": round(min(max(_f(st.get("x"), 0.5), 0), 1), 3),
                    "y": round(min(max(_f(st.get("y"), 0.5), 0), 1), 3)})
        if len(out) >= limit:
            break
    return json.dumps(out, ensure_ascii=False) if out else ""


def clip_range(content_type, rules):
    """(min, max) seconds for a content type; falls back to the general watcher limits."""
    w = rules["watcher"]
    r = rules.get("clip_length_seconds", {}).get(content_type)
    return (r[0], r[1]) if r else (w["clip_min_seconds"], w["clip_max_seconds"])


def fit_length(start, end, lo, hi, lead_max=3):
    """Clamp a clip to [lo, hi] seconds. A too-short clip gets up to `lead_max` seconds of
    lead-in before the action (never dead air at the end first), the rest after it."""
    start = max(start, 0)
    if end - start > hi:
        end = start + hi
    short = lo - (end - start)
    if short > 0:
        before = min(short, lead_max, start)
        start -= before
        end += short - before
    return int(start), int(end)


def used_spans(batch_rows, posted_rows, moments):
    """(video_id, start) of moments already in Batch or Posted."""
    spans = {(str(b.get("video_id")), _f(b.get("start_s"))) for b in batch_rows if b.get("video_id")}
    by_id = {str(m.get("moment_id")): m for m in moments}
    for p in posted_rows:
        m = by_id.get(str(p.get("moment_id")))
        if m:
            spans.add((str(m["video_id"]), _f(m.get("start_s"))))
    return spans


def span_overlap(a, b):
    """Overlap of two (start, end) spans as a share of the shorter one."""
    shorter = min(a[1] - a[0], b[1] - b[0]) or 1
    return max(min(a[1], b[1]) - max(a[0], b[0]), 0) / shorter


def gate(m, vid, start, channel_id, used, block_ids, cfg):
    if channel_id in block_ids:
        return "rejected_blocklist"
    if m.get("has_promo"):
        return "rejected_promo"
    if not m.get("standalone", True):
        return "rejected_context"
    if int(m.get("quality", 0)) < cfg["min_quality"]:
        return "rejected_low"
    if any(v == vid and abs(s - start) <= cfg["overlap_seconds"] for v, s in used):
        return "rejected_used"
    return "ready"


def _fit(x):
    try:
        return max(1, min(10, int(x)))
    except (TypeError, ValueError):
        return ""


KALLAWAY = ("subject_fast", "surprise", "payoff_fast", "works_muted", "emotion", "clean_end")


def kallaway_score(m):
    """Average of the Kallaway checklist scores (1-10), or "" if Gemini gave none."""
    xs = [max(1, min(10, int(_f(m.get(k))))) for k in KALLAWAY if m.get(k) not in (None, "")]
    return round(sum(xs) / len(xs), 1) if xs else ""


STORY = ("hook_strange", "stakes", "escalation", "turn", "promise_paid", "shows_not_tells")
STYLE_FIT = ("face_reaction", "talking", "clear_target")


def avg_score(m, keys):
    """Average of 1-10 scores for `keys`, or "" if Gemini gave none."""
    xs = [max(1, min(10, int(_f(m.get(k))))) for k in keys if m.get(k) not in (None, "")]
    return round(sum(xs) / len(xs), 1) if xs else ""


# --- rescore (8 Dec): give today's ready moments the story / style_fit scores they were found without ----

KALLAWAY_TEXT = """Also score Kallaway's checklist 1-10: `subject_fast` (who/what it is about is clear in 1-2 s), `surprise`,
`payoff_fast` (the promise happens within 5-10 s), `works_muted`, `emotion`, `clean_end`.
"""

RESCORE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"scores": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": dict({"segment": {"type": "INTEGER"}},
                           **{k: {"type": "INTEGER"} for k in STORY + STYLE_FIT + KALLAWAY}),
        "required": ["segment"],
    }}},
    "required": ["scores"],
}


def rescore_jobs(moments, now, max_age_hours=48, per_call=5):
    """Ready Watcher moments <= max_age_hours old with no `story` score, grouped per video, max per_call
    windows per Gemini call -> [{"video_id", "title", "channel_title", "rows", "windows"}], newest first."""
    by_vid = {}
    for m in moments:
        if str(m.get("source")) != "watcher" or str(m.get("gate_status")) != "ready":
            continue
        if str(m.get("story") or "").strip():
            continue
        t = _parse_time(m.get("watched_at") or m.get("created_at"))
        if t is None or (now - t).total_seconds() > max_age_hours * 3600:
            continue
        s, e = _f(m.get("start_s")), _f(m.get("end_s"))
        if e <= s:
            continue
        by_vid.setdefault(str(m["video_id"]), []).append((t, m))
    jobs = []
    for vid, items in by_vid.items():
        items.sort(key=lambda x: _f(x[1].get("start_s")))
        for i in range(0, len(items), per_call):
            chunk = [m for _, m in items[i:i + per_call]]
            jobs.append({"video_id": vid, "title": chunk[0].get("title", ""),
                         "channel_title": chunk[0].get("channel_title", ""), "rows": chunk,
                         "windows": [(_f(m["start_s"]), _f(m["end_s"])) for m in chunk],
                         "newest": max(t for t, _ in items[i:i + per_call])})
    jobs.sort(key=lambda j: j["newest"], reverse=True)
    return jobs


def rescore_prompt(job):
    segs = "\n".join(f"  segment {i}: {fmt_time(s)}-{fmt_time(e)} ({int(e - s)} s)" for i, (s, e) in enumerate(job["windows"]))
    need_k = any(not str(r.get("kallaway") or "").strip() for r in job["rows"])
    return (f"These are already-chosen clips for vertical GTA 6 Shorts from the video "
            f'"{job["title"]}" by {job["channel_title"]}. Each segment below IS one whole clip:\n{segs}\n'
            "Do not pick new moments. For EVERY segment return its `segment` number and its scores.\n"
            + STORY_TEXT + (KALLAWAY_TEXT if need_k else ""))


def rescore_updates(answer, job):
    """Gemini answer -> {moment_id: {"story", "style_fit"[, "kallaway"]}}; only the 2-3 score columns."""
    out = {}
    for sc in (answer or {}).get("scores", []):
        try:
            i = int(sc.get("segment"))
        except (TypeError, ValueError):
            continue
        if not 0 <= i < len(job["rows"]):
            continue
        row = job["rows"][i]
        upd = {"story": avg_score(sc, STORY), "style_fit": avg_score(sc, STYLE_FIT)}
        if not str(row.get("kallaway") or "").strip() and kallaway_score(sc) != "":
            upd["kallaway"] = kallaway_score(sc)
        upd = {k: v for k, v in upd.items() if v != ""}
        if upd:
            out[str(row["moment_id"])] = upd
    return out


def rescore(gem, jobs, cap):
    """Ask Gemini about each job (sequential, max `cap` calls) -> ({moment_id: updates}, notes)."""
    updates, notes = {}, []
    for job in jobs[:cap]:
        vid = job["video_id"]
        print(f"  -> rescoring {vid} ({len(job['windows'])} clips) | {job['title'][:50]}", flush=True)
        try:
            answer, model = gem.generate_json(video_parts(f"https://www.youtube.com/watch?v={vid}", job["windows"]),
                                              rescore_prompt(job), RESCORE_SCHEMA)
        except BudgetReached as e:
            notes.append(str(e))
            break
        except GeminiError as e:
            notes.append(f"{vid}: {e} (left unscored)")
            continue
        u = rescore_updates(answer, job)
        updates.update(u)
        notes.append(f"{vid} [{model}] {len(u)}/{len(job['rows'])} clips scored")
    if len(jobs) > cap:
        notes.append(f"{len(jobs) - cap} more video(s) left for another rescore run")
    return updates, notes


def warnings(m):
    """Rockstar / brand-safety warnings for the sheet. The owner decided (29 Nov) these never reject."""
    w = [name for key, name in (("is_cutscene", "cutscene"), ("gore_or_sexual", "gore/sexual"),
                                ("spoiler", "spoiler")) if m.get(key) is True]
    if m.get("gta_on_screen") is False:
        w.append("no GTA on screen")
    return ", ".join(w)


def moments_from_answer(answer, job, used, block_ids, rules, now):
    c, windows, cfg = job["candidate"], job["windows"], rules["watcher"]
    vid = str(c["video_id"])
    signal = "+".join(sorted({p for r in job["signal_rows"] for p in str(r.get("signal", "")).split("+") if p})) or "whole"
    rows, seen, mine = [], set(), []
    for m in answer.get("moments", [])[:5]:
        span = to_absolute(m, windows)
        if not span:
            continue
        lo, hi = clip_range(m.get("content_type"), rules)
        start, end = fit_length(*span, lo, hi, cfg.get("lead_in_max_seconds", 3))
        if start in seen:
            continue
        seen.add(start)
        status = gate(m, vid, start, c.get("channel_id", ""), used, block_ids, cfg)
        # no two ready moments on top of each other; neighbours (a split stretch) are fine
        if status == "ready" and any(span_overlap((start, end), sp) >= cfg.get("duplicate_overlap", 0.5)
                                     for sp in mine):
            status = "rejected_used"
        if status == "ready":
            mine.append((start, end))
        ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append({
            "moment_id": f"{vid}-g{start}", "video_id": vid, "start_s": start, "end_s": end,
            "source": "watcher", "signal": signal, "strength": int(m.get("quality", 0)),
            "reason": m.get("what_happens", ""), "content_type": m.get("content_type", ""),
            "style_tags": ", ".join(m.get("style_tags") or []), "suggested_brand": "",
            "has_promo": bool(m.get("has_promo")), "gate_status": status, "created_at": ts,
            "quality": int(m.get("quality", 0)), "standalone": bool(m.get("standalone", True)),
            "hook_idea": m.get("hook_idea", ""), "title": c.get("title", ""),
            "channel_title": c.get("channel_title", ""),
            "url": f"https://youtu.be/{vid}?t={start}", "watched_at": ts,
            "trick_fit": _fit(m.get("trick_fit")) if rules.get("viral_tricks") else "",
            "fit_note": (m.get("fit_note") or "")[:200] if rules.get("viral_tricks") else "",
            "kallaway": kallaway_score(m), "warnings": warnings(m),
            "story": avg_score(m, STORY), "style_fit": avg_score(m, STYLE_FIT),
            "hook_emoji": str(m.get("hook_emoji") or "").strip()[:8],
            "logo": m.get("logo") if m.get("logo") in ("full", "vi") else "",
            "stickers": stickers_json(m, windows, start, end),
        })
    used.update((vid, a) for a, _ in mine)   # later calls in this run skip these spots
    return rows


# --- run ----------------------------------------------------------------------------------------

def _ask(gem, job, rules):
    c = job["candidate"]
    vid = str(c["video_id"])
    what = f"{len(job['windows'])} windows" if job["windows"] else f"whole {int(_f(c.get('duration_s')))} s"
    print(f"  -> asking Gemini about {vid} ({what}) | {c.get('title', '')[:50]}", flush=True)
    url = f"https://www.youtube.com/watch?v={vid}"
    try:
        return gem.generate_json(video_parts(url, job["windows"]),
                                 build_prompt(c, job["windows"], rules), SCHEMA), None
    except GeminiError as e:
        return None, e


def _parse_time(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def still_waiting(job, now, rules):
    """A video Gemini may not open (403, or 400 not processed yet) is worth another try while it has
    Signals windows and the newest was found less than `not_ready_retry_hours` ago: a stream's
    recording is usually published and processed within hours, a private or members-only video never is."""
    found = [t for t in (_parse_time(r.get("created_at")) for r in job["signal_rows"]) if t]
    if not found:
        return False
    hours = (now - max(found)).total_seconds() / 3600
    return hours < rules["watcher"].get("not_ready_retry_hours", 24)


UPLOAD_KINDS = {"long", "short"}   # normal uploads (Scout's kinds); streams are live_now / live_vod


def upload_refused_again(c):
    """A normal upload every model already refused (watch_wait) and refuses again never opens (e.g. private or
    age-restricted): there is no stream recording to wait for. 13-14 Dec: two long uploads got 403 on every run
    (8 calls in 13 h, each new Signals window restarted the 24 h wait); those 403s all came from Flash, and
    Flash-Lite opened both on 14 Dec, so lib/gemini now asks the next model before a video counts as refused."""
    return c.get("kind") in UPLOAD_KINDS and c.get("status") == "watch_wait"


def run(gem, jobs, used, block_ids, rules, per_run_cap, now, max_minutes=None, clock=time.monotonic):
    """Ask Gemini about jobs in parallel waves (free tier allows a few requests per minute).
    Returns (moment_rows, watched_signal_ids, watched_video_ids, notes)."""
    out, watched_sig, watched_vid, notes = [], {}, {}, []
    parallel = max(int(rules["watcher"].get("parallel_calls", 1)), 1)
    started, i, sent = clock(), 0, 0
    stop = False
    while i < len(jobs) and not stop:
        if max_minutes and (clock() - started) / 60 >= max_minutes:
            notes.append(f"stopped after {max_minutes} min to stay inside free GitHub minutes")
            break
        size = min(parallel, per_run_cap - sent, gem.remaining(), len(jobs) - i)
        if size <= 0:
            if gem.remaining() <= 0:
                notes.append("daily Gemini budget used up")
            break
        wave, i, sent = jobs[i:i + size], i + size, sent + size
        with ThreadPoolExecutor(max_workers=size) as pool:
            results = list(pool.map(lambda j: _ask(gem, j, rules), wave))
        for job, (res, err) in zip(wave, results):
            c = job["candidate"]
            vid = str(c["video_id"])
            if err is not None:
                if isinstance(err, BudgetReached):
                    notes.append(str(err))
                    stop = True
                elif isinstance(err, Transient):
                    if c.get("status") == "watch_retry":  # busy twice in a row: give up
                        notes.append(f"{vid}: {err} (second time, giving up)")
                        watched_vid[vid] = "watch_failed"
                    else:
                        notes.append(f"{vid}: {err} (will retry next run)")
                        watched_vid[vid] = "watch_retry"
                elif isinstance(err, NotAccessible) and upload_refused_again(c):
                    notes.append(f"{vid}: {err} (a normal upload every model refused twice: it never opens, "
                                 "e.g. private or age-restricted: giving up)")
                    watched_vid[vid] = "watch_failed"
                elif isinstance(err, NotAccessible) and still_waiting(job, now, rules):
                    notes.append(f"{vid}: {err} (Gemini can't open it yet, e.g. a stream YouTube "
                                 "hasn't published or processed: will retry next run)")
                    watched_vid[vid] = "watch_wait"
                else:
                    notes.append(f"{vid}: {err}")
                    watched_vid[vid] = "watch_failed"  # don't retry it every run
                continue
            answer, model = res
            rows = moments_from_answer(answer, job, used, block_ids, rules, now)
            out.extend(rows)
            for r in job["signal_rows"]:
                watched_sig[str(r["moment_id"])] = "watched"
            watched_vid[vid] = "watched"
            ready = sum(1 for r in rows if r["gate_status"] == "ready")
            notes.append(f"{vid} [{model}] {len(job['windows']) or 'whole'} windows -> "
                         f"{len(rows)} moments, {ready} ready | {c.get('title', '')[:50]}")
    return out, watched_sig, watched_vid, notes


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    settings, rules = load_settings(), load_rules()
    wcfg = settings["gemini"]["watcher"]
    now = datetime.now(timezone.utc)
    try:
        client = sheets.get_client()
        ss = sheets.open_sheet(client, settings["sheet"]["id"])
        sheets.ensure_tab(ss, TAB, TABS[TAB])
        mom_ws, cand_ws = ss.worksheet(TAB), ss.worksheet("Candidates")
        moments = sheets.read_records(mom_ws)
        candidates = sheets.read_records(cand_ws)
        batch = sheets.read_records(ss.worksheet("Batch"))
        try:
            playbook = sheets.read_records(ss.worksheet("Playbook"))
        except Exception:  # no Playbook yet: default lengths
            playbook = []
        posted = sheets.read_records(ss.worksheet("Posted"))
    except sheets.SheetSetupError as e:
        print(f"WATCHER FAILED (sheet): {e}")
        return 1

    rules, cap = clip_style.apply_length(rules, playbook)
    shape_line = clip_style.describe_structure(clip_style.structure_from_playbook(playbook))
    if shape_line:
        rules = {**rules, "structure_line": shape_line}
        print(f"Story shape (from winners): {shape_line}")
    viral = examples.viral_from_playbook(playbook)
    if viral:
        rules = {**rules, "viral_tricks": viral}
        print("Viral tricks to fit moments to: " + ", ".join(t["name"] for t in viral))
    if cap:
        print(f"Clip length: max {cap} s (winning Shorts' length, Playbook style.clip_max_seconds).")
    try:
        gem = Gemini(wcfg["models"], wcfg["daily_budget"], "watcher",
                     retry_wait=rules["watcher"].get("retry_wait_seconds", 45),
                     requests_per_minute=wcfg.get("requests_per_minute"),
                     model_budgets=wcfg.get("model_budgets"))
    except GeminiError as e:
        print(f"WATCHER FAILED: {e}")
        return 1
    if argv and argv[0] == "rescore":
        max_age = settings.get("decider", {}).get("max_moment_age_hours", 48)
        jobs = rescore_jobs(moments, now, max_age)
        cap = wcfg.get("rescore_max_calls", 15)
        print(f"RESCORE: {sum(len(j['rows']) for j in jobs)} ready moments without story scores in {len(jobs)} "
              f"call(s); Gemini calls left today: {gem.remaining()} (this run max {cap}).")
        updates, notes = rescore(gem, jobs, cap)
        for n in notes:
            print(f"  {n}")
        if updates:
            sheets.set_values(mom_ws, TABS[TAB], "moment_id", updates)
        print(f"Rescored {len(updates)} moments (only story / style_fit / missing kallaway written). Gemini calls "
              f"this run: {gem.calls_this_run}; left today: {gem.remaining()}.")
        return 0
    total = wcfg["daily_budget"] + sum((wcfg.get("model_budgets") or {}).values())
    per_run = min(math.ceil(total / wcfg.get("runs_per_day", 1)), wcfg.get("max_calls_per_run", 99))
    jobs = pick_jobs(candidates, moments, rules)
    block_ids = {b if isinstance(b, str) else b.get("channel_id") for b in load_blocklist().get("channels", [])}
    print(f"{len(jobs)} videos waiting; Gemini calls left today: {gem.remaining()} "
          f"(this run max {per_run}).")
    rows, watched_sig, watched_vid, notes = run(
        gem, jobs, used_spans(batch, posted, moments), block_ids, rules, per_run, now,
        max_minutes=rules["watcher"].get("max_run_minutes"))
    for n in notes:
        print(f"  {n}")

    upd, new = sheets.upsert_rows(mom_ws, TABS[TAB], "moment_id", rows,
                                  preserve=("gate_status", "created_at"))
    if watched_sig:
        sheets.set_column(mom_ws, TABS[TAB], "moment_id", "gate_status", watched_sig)
    if watched_vid:
        sheets.set_column(cand_ws, TABS["Candidates"], "video_id", "status", watched_vid)
    ready = sum(1 for r in rows if r["gate_status"] == "ready")
    print(f"Moments: {new} new ({ready} ready), {upd} updated. Gemini calls this run: "
          f"{gem.calls_this_run}; left today: {gem.remaining()} (Flash {gem.remaining(wcfg['models'][0])}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
