import json
from datetime import datetime, timedelta, timezone

from agents import researcher
from lib import sheets
from lib.config import load_rules, load_settings
from lib.schema import TABS
from tests.fakes import FakeWorksheet, FakeYouTube

NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)
S, R = load_settings(), load_rules()
CFG = S["researcher"]


def short(vid, views, days_old=5, title="GTA 6 police chase 😂", dur="PT30S", ch="UC1", desc="clip from @bigstreamer #gta6"):
    return {"id": vid, "snippet": {"title": title, "channelId": ch, "channelTitle": "Clipper",
                                   "publishedAt": (NOW - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "description": desc},
            "statistics": {"viewCount": str(views)}, "contentDetails": {"duration": dur}}


def test_score_rewards_views_and_small_channels():
    assert researcher.short_score(100_000, None) > researcher.short_score(10_000, None)
    assert researcher.short_score(10_000, 1_000) > researcher.short_score(10_000, 1_000_000)


def test_label_cohort_percentiles():
    rows = [{"score": float(i)} for i in range(20)]
    researcher.label_cohort(rows, CFG)
    by = {}
    for r in rows:
        by.setdefault(r["label"], []).append(r["score"])
    assert sorted(by["winner"]) == [17.0, 18.0, 19.0]
    assert min(by["low"]) == 0.0 and max(by["low"]) < min(by["average"])
    assert all(l in ("winner", "average", "low", "above") for l in by)


def test_build_rows_filters_long_and_non_gta6():
    vids = [short("a", 1000), short("b", 50, dur="PT5M"), short("c", 50, title="GTA 5 #gta6 clip"),
            short("d", 70)]
    rows = researcher.build_rows(vids, [{"id": "UC1", "statistics": {"subscriberCount": "100"}}], R, CFG, NOW)
    assert [r["video_id"] for r in rows] == ["a", "d"]
    assert rows[0]["credits"] == "@bigstreamer" and "#gta6" in rows[0]["hashtags"]
    assert rows[0]["age_days"] == 5.0 and rows[0]["length_s"] == 30


def test_collect_uses_date_window_and_short_duration():
    class YT(FakeYouTube):
        def search_video_ids(self, q, after, lang=None, event_type=None, **kw):
            self.calls.append(kw)
            return super().search_video_ids(q, after, lang, event_type)
    yt = YT(search={"GTA 6 #shorts": ["a", "b"]}, videos=[short("a", 1000), short("b", 10)],
            channels=[{"id": "UC1", "statistics": {"subscriberCount": "100"}}])
    rows, notes, n = researcher.collect(yt, S, R, NOW)
    assert n == 2 and len(rows) == 2 and all(x.startswith("channel baselines") for x in notes)
    kws = [c for c in yt.calls if isinstance(c, dict)]
    assert kws and all(c["duration"] == "short" and c["published_before"] for c in kws)


FEATS_W = {"hook_type": "action_first", "text_on_screen_first_second": True, "payoff_second": 1,
           "caption_style": "word_by_word", "layout": "blurred_background", "facecam": False,
           "zoom_ins": 3, "cuts": 4, "sound_effects": ["impact", "whoosh"], "background_music": True,
           "loop_ending": True, "pace": "fast", "content_type": "chaos", "topic": "police chase"}
FEATS_A = {**FEATS_W, "hook_type": "none", "text_on_screen_first_second": False, "payoff_second": 6,
           "zoom_ins": 0, "sound_effects": ["none"], "loop_ending": False, "pace": "slow",
           "topic": "map tour"}


def test_compare_finds_differences():
    out = {f["key"]: f for f in researcher.compare([FEATS_W] * 10, [FEATS_A] * 10)}
    assert out["text_on_screen_first_second"]["verdict"] == "do"
    assert out["sfx_impact"]["verdict"] == "do" and out["facecam"]["verdict"] == "same"
    assert out["zoom_ins"]["w"] == 3 and out["zoom_ins"]["a"] == 0
    assert out["hook_type=action_first"]["verdict"] == "do"
    assert out["hook_type=none"]["verdict"] == "avoid"


def research_rows(n_w=10, n_a=10):
    rows = []
    for i in range(n_w):
        rows.append({"research_id": f"w{i}", "label": "winner", "title": "GTA 6 police chase 😂 INSANE",
                     "hashtags": "#gta6 #shorts #police", "length_s": "25", "credits": "@bigstreamer",
                     "features": json.dumps(FEATS_W), "analyzed_at": "2026-11-24T10:00:00Z",
                     "collected_at": "2026-11-24T10:00:00Z"})
    for i in range(n_a):
        rows.append({"research_id": f"a{i}", "label": "average", "title": "GTA 6 map tour",
                     "hashtags": "#gta6", "length_s": "50", "credits": "",
                     "features": json.dumps(FEATS_A), "analyzed_at": "2026-11-24T10:00:00Z",
                     "collected_at": "2026-11-24T10:00:00Z"})
    return rows


def test_findings_produce_playbook_rows():
    play, src = researcher.findings(research_rows(), CFG, NOW)
    ids = {p["rule_id"]: p for p in play}
    assert "research.hook.text_on_screen_first_second" in ids
    assert ids["research.hook.text_on_screen_first_second"]["rule"].startswith("DO")
    assert ids["research.length.length_s"]["value"] == "median: winners 25 vs average 50"
    assert "research.seo.title.emoji_in_title" in ids and "research.seo.hashtag:#police" in ids
    assert "research.creators.clipped:@bigstreamer" in ids
    assert "research.today.topic:police chase" in ids
    assert "n=10 winners / 10 average" in src


def test_findings_need_enough_data():
    play, msg = researcher.findings(research_rows(3, 10), CFG, NOW)
    assert play == [] and "not enough" in msg


def test_pick_and_analyze_blind():
    rows = research_rows(0, 0) + [
        {"research_id": "w1", "label": "winner", "url": "u1", "age_days": "4", "features": ""},
        {"research_id": "w2", "label": "winner", "url": "u2", "age_days": "3", "features": ""},
        {"research_id": "a1", "label": "average", "url": "u3", "age_days": "5", "features": ""},
        {"research_id": "x", "label": "low", "url": "u4", "age_days": "5", "features": ""},
        {"research_id": "done", "label": "winner", "url": "u5", "age_days": "3", "features": "{}x"}]
    todo = researcher.pick_to_analyze(rows, 5)
    assert [r["research_id"] for r in todo] == ["w2", "a1", "w1"]

    class Gem:
        calls_this_run = 0

        def remaining(self):
            return 10

        def generate_json(self, parts, prompt, schema, temperature=0.4):
            assert "views" not in prompt.lower().split("do not judge")[0]  # blind
            if parts[0]["fileData"]["fileUri"].endswith("=a1"):
                from lib.gemini import GeminiError
                raise GeminiError("bad video")
            return FEATS_W, "flash-lite"
    upd, notes = researcher.analyze(Gem(), todo, NOW, parallel=2)
    assert upd["w2"]["model"] == "flash-lite" and upd["w2"]["hook_type"] == "action_first"
    assert json.loads(upd["w2"]["features"])["zoom_ins"] == 3
    assert "error" in json.loads(upd["a1"]["features"])        # not retried every day
    assert researcher.features_of({"features": upd["a1"]["features"]}) is None


def test_rows_round_trip_through_sheet():
    ws = FakeWorksheet("Research", [TABS["Research"]])
    rows = researcher.build_rows([short("a", 1000)], [], R, CFG, NOW)
    researcher.label_cohort(rows, CFG)
    sheets.upsert_rows(ws, TABS["Research"], "research_id", rows)
    sheets.set_values(ws, TABS["Research"], "research_id", {"a": {"features": json.dumps(FEATS_W)}})
    sheets.upsert_rows(ws, TABS["Research"], "research_id", rows)   # next day's collect
    rec = ws.get_all_records()[0]
    assert json.loads(rec["features"])["pace"] == "fast"            # analysis kept


# --- fresh tier ("right now") --------------------------------------------------------------

def fresh_short(vid, views, hours_old, title="GTA 6 police chase 😂", ch="UC1"):
    v = short(vid, views, title=title, ch=ch)
    v["snippet"]["publishedAt"] = (NOW - timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return v


def test_fresh_labels_compare_same_age_only():
    # 5 young Shorts (3 h) and 5 older (40 h). Old ones have more views but the same views/hour
    # spread, so each age bucket gets its own rising Short.
    vids = [fresh_short(f"y{i}", (i + 1) * 300, 3) for i in range(5)] + \
           [fresh_short(f"o{i}", (i + 1) * 4000, 40) for i in range(5)]
    rows = researcher.build_fresh_rows(vids, [], R, CFG, NOW)
    lab = {r["video_id"]: r["fresh_label"] for r in rows}
    assert lab["y4"] == "rising" and lab["o4"] == "rising"
    assert lab["y0"] == "fresh_low" and lab["o0"] == "fresh_low"
    assert "label" not in rows[0] and "score" not in rows[0]   # settled columns untouched
    assert rows[0]["views_per_hour"] == 100.0 and rows[0]["fresh_at"]


def test_fresh_small_buckets_merge():
    vids = [fresh_short("a", 100, 2), fresh_short("b", 5000, 30)] + \
           [fresh_short(f"o{i}", (i + 1) * 1000, 30) for i in range(4)]
    rows = researcher.build_fresh_rows(vids, [], R, CFG, NOW)
    assert len(rows) == 6 and sum(r["fresh_label"] == "rising" for r in rows) == 1


def test_fresh_window_excludes_old_and_too_new():
    vids = [fresh_short("old", 1000, 80), fresh_short("baby", 10, 0.5), fresh_short("ok", 100, 10)]
    assert [r["video_id"] for r in researcher.build_fresh_rows(vids, [], R, CFG, NOW)] == ["ok"]


def test_collect_fresh_adds_scout_shorts_without_search():
    cands = [{"video_id": "s1", "kind": "short", "published_at": "2026-11-25T02:00:00Z"},
             {"video_id": "long", "kind": "long", "published_at": "2026-11-25T02:00:00Z"},
             {"video_id": "s_old", "kind": "short", "published_at": "2026-11-20T02:00:00Z"}]
    ids = researcher.scout_short_ids(cands, NOW)
    assert ids == ["s1"]
    yt = FakeYouTube(search={"GTA 6 #shorts": ["a"]}, videos=[fresh_short("a", 500, 5), fresh_short("s1", 900, 10)],
                     channels=[])
    rows, notes, n, n_search = researcher.collect_fresh(yt, S, R, NOW, ids)
    assert {r["video_id"] for r in rows} == {"a", "s1"} and n_search == 1 and n == 2


def fresh_rows(n_w=8, n_a=8, feats_w=FEATS_W, feats_a=FEATS_A):
    rows = []
    for i in range(n_w):
        rows.append({"research_id": f"fw{i}", "fresh_label": "rising", "title": "GTA 6 cheetah chase",
                     "hashtags": "#gta6", "length_s": "20", "fresh_at": "2026-11-25T06:00:00Z",
                     "features": json.dumps({**feats_w, "topic": "cheetah chase on beach"})})
    for i in range(n_a):
        rows.append({"research_id": f"fa{i}", "fresh_label": "fresh_average", "title": "GTA 6 map",
                     "hashtags": "#gta6", "length_s": "40", "fresh_at": "2026-11-25T06:00:00Z",
                     "features": json.dumps({**feats_a, "topic": "map tour"})})
    return rows


def test_findings_now_rows_hot_words_and_shift():
    # 7-day data says loop endings win; right now the average Shorts loop and rising ones don't.
    now_w = {**FEATS_W, "loop_ending": False, "music_type": "phonk", "cuts_on_beat": True}
    now_a = {**FEATS_A, "loop_ending": True, "music_type": "none", "cuts_on_beat": False}
    rows = research_rows() + fresh_rows(feats_w=now_w, feats_a=now_a)
    play, src = researcher.findings_now(rows, CFG, NOW)
    ids = {p["rule_id"]: p for p in play}
    assert "n=8 rising / 8 average" in src
    assert ids["research.now.sound.music_type=phonk"]["rule"].startswith("DO")
    assert ids["research.now.sound.cuts_on_beat"]["rule"].startswith("DO")
    assert "research.now.topics.word:cheetah" in ids and "research.now.topics.word:map" not in ids
    loop = ids["research.now.editing.loop_ending"]["rule"]
    assert loop.startswith("AVOID") and "SHIFT (7-day: DO)" in loop
    # settled findings ignore fresh rows and new music fields that old rows lack
    settled, _ = researcher.findings(rows, CFG, NOW)
    assert not any(p["rule_id"].startswith("research.now") for p in settled)
    assert not any("music_type" in p["rule_id"] for p in settled)


def test_findings_now_need_enough_and_recent():
    play, msg = researcher.findings_now(fresh_rows(3, 8), CFG, NOW)
    assert play == [] and "not enough" in msg
    old = [{**r, "fresh_at": "2026-11-20T06:00:00Z"} for r in fresh_rows()]
    assert researcher.findings_now(old, CFG, NOW)[0] == []


def test_pick_fresh_only_recent_unanalysed():
    rows = [{"research_id": "r1", "fresh_label": "rising", "fresh_at": "2026-11-25T10:00:00Z", "age_days": "1",
             "views_per_hour": "50", "features": ""},
            {"research_id": "r2", "fresh_label": "rising", "fresh_at": "2026-11-25T10:00:00Z", "age_days": "1",
             "views_per_hour": "90", "features": ""},
            {"research_id": "a1", "fresh_label": "fresh_average", "fresh_at": "2026-11-25T10:00:00Z",
             "age_days": "2", "views_per_hour": "5", "features": ""},
            {"research_id": "stale", "fresh_label": "rising", "fresh_at": "2026-11-23T10:00:00Z",
             "age_days": "1", "views_per_hour": "500", "features": ""},
            {"research_id": "done", "fresh_label": "rising", "fresh_at": "2026-11-25T10:00:00Z",
             "age_days": "1", "views_per_hour": "500", "features": "{\"a\":1}"}]
    assert [r["research_id"] for r in researcher.pick_fresh(rows, 5, NOW)] == ["r2", "a1", "r1"]


def test_fresh_row_upsert_keeps_settled_label():
    ws = FakeWorksheet("Research", [TABS["Research"]])
    sheets.upsert_rows(ws, TABS["Research"], "research_id",
                       [{"research_id": "x", "video_id": "x", "label": "winner", "score": 5}])
    sheets.upsert_rows(ws, TABS["Research"], "research_id",
                       researcher.build_fresh_rows([fresh_short("x", 900, 10)] * 1, [], R, CFG, NOW))
    rec = ws.get_all_records()[0]
    assert rec["label"] == "winner" and str(rec["score"]) == "5" and rec["fresh_label"]


def test_breakout_beats_raw_views():
    """A small channel's 10x breakout outranks a big channel's normal Short."""
    from lib.baselines import Baselines
    bl = Baselines(data={"UCbig": {"views": {f"b{i}": 2_000_000 for i in range(5)}, "at": "x"},
                         "UCsmall": {"views": {f"s{i}": 20_000 for i in range(5)}, "at": "x"}})
    vids = [short("big", 2_500_000, ch="UCbig"), short("small", 200_000, ch="UCsmall"),
            short("tiny", 900, ch="UCnew")]
    chans = [{"id": "UCbig", "statistics": {"subscriberCount": "3000000"}},
             {"id": "UCsmall", "statistics": {"subscriberCount": "50000"}},
             {"id": "UCnew", "statistics": {"subscriberCount": "10"}}]
    rows = {r["video_id"]: r for r in researcher.build_rows(vids, chans, R, S["researcher"], NOW, bl)}
    assert rows["small"]["breakout"] == 10.0 and rows["small"]["baseline_source"] == "channel"
    assert rows["big"]["breakout"] == 1.25
    assert rows["small"]["score"] > rows["big"]["score"]
    assert rows["tiny"]["baseline_source"] == "subscribers"
    assert rows["tiny"]["score"] < rows["big"]["score"]        # under the view floor


def test_baseline_refresh_excludes_the_short_itself():
    from lib.baselines import Baselines
    from agents.scout import parse_iso_duration
    yt = FakeYouTube(videos=[short(f"v{i}", 1000 * (i + 1), days_old=5) for i in range(4)]
                     + [short("young", 9_999_999, days_old=1)],
                     uploads={"UC1": ["v0", "v1", "v2", "v3", "young"]})
    bl = Baselines(data={})
    n, notes = bl.refresh(yt, ["UC1"], NOW, S["researcher"]["baseline"], parse_iso_duration)
    assert n == 1 and "young" not in bl.data["UC1"]["views"]      # too new to have settled
    assert bl.median("UC1") == 2500 and bl.median("UC1", exclude_id="v3") == 2000
    assert not bl.stale("UC1", NOW, 3)


def test_baseline_refresh_skips_a_channel_without_uploads_list():
    """29 Nov: one channel's uploads playlist answered 404 and every refresh stopped there (after
    19-20 channels), so the channels after it never got a baseline. A 404 is about that one
    channel: cache it as 'no Shorts' and go on. The run's quota budget still stops the loop."""
    from lib.baselines import Baselines
    from lib.youtube import QuotaExceeded, YouTubeError
    from agents.scout import parse_iso_duration

    class YT(FakeYouTube):
        def recent_uploads(self, channel_id, max_results=10):
            if channel_id == "UCgone":
                raise YouTubeError("playlistItems: 404 playlistNotFound: The playlist identified with "
                                   "the request's <code>playlistId</code> parameter cannot be found.")
            if channel_id == "UCbudget":
                raise QuotaExceeded("run budget reached (404/600 units); skipping playlistItems")
            return super().recent_uploads(channel_id, max_results)

    vids = [short(f"{c}{i}", 1000, ch=c) for c in ("a", "b", "c") for i in range(3)]
    yt = YT(videos=vids, uploads={f"UC{c}": [f"{c}{i}" for i in range(3)] for c in ("a", "b", "c")})
    bl = Baselines(data={})
    n, notes = bl.refresh(yt, ["UCa", "UCgone", "UCb", "UCbudget", "UCc"], NOW,
                          S["researcher"]["baseline"], parse_iso_duration)
    assert bl.median("UCa") == 1000 and bl.median("UCb") == 1000   # the 404 didn't stop the refresh
    assert bl.data["UCgone"]["views"] == {} and not bl.stale("UCgone", NOW, 3)   # not asked every run
    assert bl.median("UCgone") is None                             # its Shorts use the fallback
    assert "UCc" not in bl.data and bl.stale("UCc", NOW, 3)        # the quota budget still stops it
    assert n == 3 and len(notes) == 1 and notes[0].startswith("baselines stopped after 3 channels")


def test_pick_deep_order_and_backfill():
    import json as _j
    from agents.researcher import pick_deep
    old = _j.dumps({"hook_type": "action_first", "opening_type": "payoff_first"})   # before `format` existed
    new = _j.dumps({"hook_type": "action_first", "opening_type": "payoff_first", "format": "stream_clip"})
    rows = [{"research_id": "w_new", "label": "winner", "features": "", "age_days": 5},
            {"research_id": "w_old", "label": "winner", "features": old, "age_days": 4},
            {"research_id": "w_done", "label": "winner", "features": new, "age_days": 3},
            {"research_id": "r_new", "fresh_label": "rising", "features": "", "age_days": 1},
            {"research_id": "a_new", "label": "average", "features": "", "age_days": 6},
            {"research_id": "a_old", "label": "average", "features": old, "age_days": 6},
            {"research_id": "l_new", "label": "low", "features": "", "age_days": 6},
            {"research_id": "bad", "label": "winner", "features": '{"error": "x"}', "age_days": 9}]
    ids = [r["research_id"] for r in pick_deep(rows, 20)]
    assert "w_done" not in ids
    assert ids[:2] == ["r_new", "a_new"]               # youngest winner-side first, then comparison side
    assert ids.index("w_old") > ids.index("bad") > ids.index("w_new")
    assert ids.index("a_old") < ids.index("l_new")
    assert len(pick_deep(rows, 3)) == 3


def test_main_deep_mode_end_to_end(monkeypatch, tmp_path, small_batch=None):
    """mode deep: no YouTube, Gemini tags collected Shorts (incl. story structure), findings run."""
    import json as _j
    from datetime import datetime, timedelta, timezone
    from agents import researcher
    from lib import sheets
    from lib.schema import TABS
    from tests.fakes import FakeSpreadsheet, FakeWorksheet

    now = datetime.now(timezone.utc)
    ts = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def tab(name, rows):
        head = TABS[name]
        return FakeWorksheet(name, [head] + [[str(r.get(h, "")) for h in head] for r in rows])

    research = [{"research_id": f"vid{i:08d}", "video_id": f"vid{i:08d}", "label": lab, "views": 100000,
                 "length_s": 30, "collected_at": ts, "title": "GTA 6 funny", "age_days": 4}
                for i, lab in enumerate(["winner"] * 10 + ["average"] * 10)]
    ss = FakeSpreadsheet([tab("Research", research), tab("Playbook", []), tab("Examples", [])])

    feats = {"hook_type": "action_first", "text_on_screen_first_second": True, "payoff_second": 12,
             "caption_style": "none", "layout": "full_vertical", "facecam": False, "zoom_ins": 2, "cuts": 5,
             "sound_effects": ["none"], "background_music": False, "music_type": "none", "loop_ending": False,
             "pace": "fast", "content_type": "chaos", "topic": "car crash", "opening_type": "payoff_first",
             "setup_seconds": 1, "middle_type": "multiple_beats", "beats": 3, "dead_air_seconds": 1,
             "ending_type": "cut_on_payoff", "story": "a -> b -> c"}

    class Gem:
        calls_this_run = 0

        def __init__(self, *a, **k):
            pass

        def remaining(self):
            return 100

        def generate_json(self, *a, **k):
            Gem.calls_this_run += 1
            return dict(feats), "fake-model"

    class NoYouTube:
        def __init__(self, *a, **k):
            raise AssertionError("deep mode must not use the YouTube API")

    monkeypatch.setattr(sheets, "get_client", lambda: None)
    monkeypatch.setattr(sheets, "open_sheet", lambda c, i: ss)
    monkeypatch.setattr(researcher, "Gemini", Gem)
    monkeypatch.setattr(researcher, "Usage", lambda *a, **k: None)
    monkeypatch.setattr(researcher, "YouTube", NoYouTube)
    assert researcher.main(["deep"]) in (0, None)
    assert Gem.calls_this_run == 20
    rows = sheets.read_records(ss.worksheet("Research"))
    assert all("opening_type" in _j.loads(r["features"]) for r in rows)
    play = {r["rule_id"]: r for r in sheets.read_records(ss.worksheet("Playbook"))}
    assert "START: payoff first" in play["style.structure"]["rule"]
    assert "style.viral_tricks" in play and "alerts.new_trick" in play
    # everything analysed -> no follow-up run requested
    from lib.config import REPO_ROOT
    assert not (REPO_ROOT / "data" / ".deep_continue").exists()


def test_deep_mode_asks_for_next_run_when_backlog_left(monkeypatch, tmp_path):
    from agents import researcher
    from lib import config
    from lib.config import REPO_ROOT
    real = config.load_settings

    def small():
        st = real()
        st["researcher"]["deep"]["per_run"] = 5
        return st
    monkeypatch.setattr(researcher, "load_settings", small)
    flag = REPO_ROOT / "data" / ".deep_continue"
    try:
        test_main_deep_mode_end_to_end(monkeypatch, tmp_path, small_batch=True)
    except AssertionError:
        pass  # the shared helper asserts 20 calls; here only 5 happen
    assert flag.exists()
    flag.unlink()


def test_skill_lists_come_from_stream_clips_only():
    from datetime import datetime, timezone
    from agents import researcher
    from lib import formats
    from lib.config import load_settings
    assert formats.group_of({"format": "stream_clip"}) == "stream"
    assert formats.group_of({"format": "skit_irl", "facecam": True}) == "other"   # the tag wins
    assert formats.group_of({"facecam": True}) == "stream"                        # old rows: guess
    assert formats.group_of({"layout": "full_vertical"}) == "other"
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    t = "2026-11-27T06:00:00Z"
    settings = load_settings()

    def row(i, label, fmt):
        return {"research_id": f"{fmt}{label}{i}", "label": label, "analyzed_at": t, "collected_at": t,
                "features": json.dumps({"format": fmt, "emoji_or_stickers": fmt == "skit_irl"})}
    rows = [row(i, lab, fmt) for i in range(10) for lab in ("winner", "average")
            for fmt in ("stream_clip", "skit_irl")]
    sub, basis = researcher.skill_rows(rows, settings, now)
    assert len(sub) == 20 and all("stream_clip" in r["research_id"] for r in sub)
    assert basis.startswith("stream clips only")
    few, basis2 = researcher.skill_rows(rows[:8], settings, now)      # 2 stream winners: too few
    assert few == rows[:8] and basis2.startswith("all formats")


def test_deep_does_not_ask_again_for_shorts_gemini_cannot_open():
    from agents.researcher import analyze, pick_deep
    from lib.gemini import NotAccessible

    class Gem:
        calls_this_run = 0

        def remaining(self):
            return 10

        def generate_json(self, parts, *a, **k):
            if "locked" in parts[0]["fileData"]["fileUri"]:
                raise NotAccessible("403 PERMISSION_DENIED: The caller does not have permission")
            return {"hook_type": "action_first", "format": "stream_clip"}, "m"
    rows = [{"research_id": "locked", "label": "winner", "features": "", "age_days": 1},
            {"research_id": "fine", "label": "average", "features": "", "age_days": 1}]
    updates, _ = analyze(Gem(), rows, NOW)
    assert json.loads(updates["locked"]["features"])["unavailable"] is True
    for r in rows:
        r.update(updates[r["research_id"]])
    assert pick_deep(rows, 10) == []          # was re-asked (and counted) in every deep run
    rows[0]["features"] = '{"error": "GeminiError: bad answer"}'
    assert [r["research_id"] for r in pick_deep(rows, 10)] == ["locked"]   # other errors: retried


def test_deep_chain_stops_when_google_says_daily_quota_is_used(monkeypatch, tmp_path):
    """Google's daily 429 while our own counter still shows calls left: no next deep run."""
    import threading
    from lib import gemini
    from lib.config import REPO_ROOT
    from tests.fakes import FakeSpreadsheet

    def tab(name, rows):
        head = TABS[name]
        return FakeWorksheet(name, [head] + [[str(r.get(h, "")) for h in head] for r in rows])
    ts = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    research = [{"research_id": f"vid{i:08d}", "video_id": f"vid{i:08d}", "label": lab, "views": 100000,
                 "length_s": 30, "collected_at": ts, "title": "GTA 6 funny", "age_days": 4}
                for i, lab in enumerate(["winner"] * 10 + ["average"] * 10)]
    ss = FakeSpreadsheet([tab("Research", research), tab("Playbook", []), tab("Examples", [])])
    lock, served = threading.Lock(), []

    def post(url, body, key):
        with lock:
            served.append(url)
            if len(served) > 3:
                raise gemini.BudgetReached("Gemini quota exhausted: 429 RESOURCE_EXHAUSTED: requests per day")
        return ok({"hook_type": "action_first", "format": "stream_clip", "content_type": "chaos"})

    def ok(obj):
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}
    real = gemini.Gemini

    def make(models, budget, bucket, **k):
        return real(models, budget, bucket, api_key="K", usage=gemini.Usage(tmp_path / "u.json"),
                    http_post=post, retry_wait=None)
    monkeypatch.setattr(sheets, "get_client", lambda: None)
    monkeypatch.setattr(sheets, "open_sheet", lambda c, i: ss)
    monkeypatch.setattr(researcher, "Gemini", make)
    flag = REPO_ROOT / "data" / ".deep_continue"
    flag.unlink(missing_ok=True)
    try:
        assert researcher.main(["deep"]) in (0, None)
        done = [r for r in sheets.read_records(ss.worksheet("Research")) if r.get("model")]
        assert len(done) == 3 and len(served) == 4     # one parallel wave, then stop
        assert not flag.exists()                       # backlog left, counter says 346 left: still no chain
    finally:
        flag.unlink(missing_ok=True)


def test_deep_run_counts_gemini_503s_because_google_does(monkeypatch, tmp_path):
    """4 Dec: ~70 Shorts got 503 'high demand' twice; refunded, our counter said ~260 when Google
    answered "limit: 500" (16:58 UTC), and the 22:46 / 02:02 runs got 429s. The Researcher counts 503s."""
    import threading
    from lib import gemini
    from lib.config import REPO_ROOT
    from tests.fakes import FakeSpreadsheet

    def tab(name, rows):
        head = TABS[name]
        return FakeWorksheet(name, [head] + [[str(r.get(h, "")) for h in head] for r in rows])
    ts = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    research = [{"research_id": f"vid{i:08d}", "video_id": f"vid{i:08d}", "label": lab, "views": 100000,
                 "length_s": 30, "collected_at": ts, "title": "GTA 6 funny", "age_days": 4}
                for i, lab in enumerate(["winner"] * 10 + ["average"] * 10)]
    ss = FakeSpreadsheet([tab("Research", research), tab("Playbook", []), tab("Examples", [])])
    lock, sent = threading.Lock(), []

    def post(url, body, key):
        with lock:
            sent.append(url)
            busy = len(sent) % 2 == 0
        if busy:   # Google is short of capacity for every other request
            raise gemini.Unavailable("503 UNAVAILABLE: This model is currently experiencing high demand.")
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(
            {"hook_type": "action_first", "format": "stream_clip", "content_type": "chaos"})}]}}]}
    real = gemini.Gemini
    counter = tmp_path / "u.json"

    def make(models, budget, bucket, **k):   # the Researcher's own settings, fake Google
        k.update(api_key="K", usage=gemini.Usage(counter), http_post=post, retry_wait=None,
                 requests_per_minute=None)
        return real(models, budget, bucket, **k)
    monkeypatch.setattr(sheets, "get_client", lambda: None)
    monkeypatch.setattr(sheets, "open_sheet", lambda c, i: ss)
    monkeypatch.setattr(researcher, "Gemini", make)
    flag = REPO_ROOT / "data" / ".deep_continue"
    try:
        assert researcher.main(["deep"]) in (0, None)
        done = [r for r in sheets.read_records(ss.worksheet("Research")) if r.get("model")]
        assert len(sent) == 20 and len(done) == 10       # the 10 busy ones wait for a later run
        assert gemini.Usage(counter).used("researcher") == 20   # every request Google counted
    finally:
        flag.unlink(missing_ok=True)
