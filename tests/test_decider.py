import json
from datetime import datetime, timedelta, timezone

from agents import decider, publish_batch
from lib.config import load_rules, load_settings

S, R = load_settings(), load_rules()
NOW = datetime(2026, 11, 23, 13, tzinfo=timezone.utc)   # 18:30 IST


def mom(mid, vid, quality=8, ct="chaos", hours_ago=3, status="ready", channel="Creator A", sat=""):
    t = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"moment_id": mid, "video_id": vid, "start_s": "100", "end_s": "125", "source": "watcher",
            "gate_status": status, "quality": str(quality), "content_type": ct, "watched_at": t,
            "reason": "cop car flips off a bridge", "hook_idea": "Cops flip off bridge",
            "title": "GTA 6 police chase stream", "channel_title": channel, "style_tags": "police chase, crash",
            "saturation": sat}


def test_ramp_by_date():
    assert decider.clips_per_brand(S, "2026-11-18") == 5
    s = {**S, "batch": {**S["batch"], "clips_per_brand_by_date": {"2026-11-21": 3, "2026-11-25": 4}}}
    assert decider.clips_per_brand(s, "2026-11-18") == 5       # before the first date: default
    assert decider.clips_per_brand(s, "2026-11-22") == 3
    assert decider.clips_per_brand(s, "2026-12-01") == 4


def test_score_uses_label_age_and_saturation():
    cfg = S["decider"]
    base = decider.moment_score(mom("a", "v"), "", NOW, cfg)
    assert decider.moment_score(mom("a", "v"), "Breakout", NOW, cfg) > base
    assert decider.moment_score(mom("a", "v", hours_ago=30), "", NOW, cfg) < base
    assert decider.moment_score(mom("a", "v", sat="2 Shorts already show it (top 5,000 views)"), "", NOW, cfg) < base


def test_pick_limits_per_video_creator_and_age():
    cfg = S["decider"]
    moments = [mom("a1", "v1", 9), mom("a2", "v1", 9), mom("a3", "v1", 9),            # 3 from one video
               mom("b1", "v2", 8, channel="Creator A"), mom("c1", "v3", 8, channel="Creator A"),
               mom("old", "v4", 10, hours_ago=60), mom("used", "v5", 10, status="in_batch"),
               mom("d1", "v6", 6, channel="Creator B")]
    cand = {"v1": {"channel_id": "UCa"}, "v2": {"channel_id": "UCa"}, "v3": {"channel_id": "UCa"},
            "v6": {"channel_id": "UCb"}}
    got = [m["moment_id"] for m in decider.pick(moments, [], cand, NOW, cfg, 10)]
    assert got == ["a1", "a2", "b1", "d1"]       # max 2 per video, max 3 per creator, no old/used


def test_assign_spreads_brands_and_types():
    picked = [{**mom(f"m{i}", f"v{i}", ct=ct), "_creator": f"c{i}"}
              for i, ct in enumerate(["chaos", "chaos", "news", "reaction", "chaos", "secret"])]
    slots = {"a": 2, "b": 2, "c": 2}
    out = decider.assign(picked, slots)
    per = {}
    for m in out:
        per.setdefault(m["_brand"], []).append(m["content_type"])
    assert sorted(len(v) for v in per.values()) == [2, 2, 2]
    assert all(v.count("chaos") <= 1 for v in per.values())


def test_finish_clip_is_always_valid():
    m = {**mom("v1-g100", "v1"), "_brand": "wasted_again"}
    texts = [
        {"hook_text": "this hook text is far too long for the screen", "title_label": "flip",
         "title": "Police chase where the cop car flips off the bridge and lands in the ocean wow",
         "what_happens": "Cop flips", "topic_hashtags": ["GTA6Police", "#GTA6", "bad tag!"],
         "ig_first_line": "x" * 200},
        decider.fallback_text(m),
    ]
    moments = {"v1-g100": {**m, "gate_status": "ready"}}
    for t in texts:
        clip = decider.finish_clip(m, t, R)
        good, bad = publish_batch.build_rows({"batch_id": "2026-11-23", "clips": [clip]}, moments, [], S, R)
        assert bad == [], bad
        assert clip["title"].lower().startswith("gta 6") and len(clip["title"]) <= 60
    clip = decider.finish_clip(m, texts[0], R)
    assert clip["hashtags"] == "#GTA6 #GTA6Shorts #Shorts #GTA6Police #badtag"
    assert clip["title_label"] == "FLIP GTA 6" or len(clip["title_label"].split()) >= 2


def test_long_titles_are_cut_on_a_whole_phrase():
    # 1 Dec batch: Gemini's titles were over 60 chars; the plain cut left these on YouTube
    cut = decider._cut_title
    assert cut("GTA 6 patch finally fixes broken wanted levels with no witnesses 🚨", 60) == \
        "GTA 6 patch finally fixes broken wanted levels 🚨"          # was "... with no"
    assert cut("GTA 6 update triggers crazy police shootout after store update 🔫", 60) == \
        "GTA 6 update triggers crazy police shootout 🔫"             # was "... after store"
    assert cut("GTA 6 streamer gives brutal motivation speech about failing exams 📚", 60) == \
        "GTA 6 streamer gives brutal motivation speech 📚"
    # only the emoji didn't fit: keep every word
    assert cut("GTA 6 credits duration shocks streamer playing until finish 😳", 60) == \
        "GTA 6 credits duration shocks streamer playing until finish"
    # short titles untouched; never cut so much that less than half is left
    assert cut("GTA 6 bike crash 💀", 60) == "GTA 6 bike crash 💀"
    assert cut("GTA 6 Lucia and Jason rob a bank in the craziest heist ever seen in Vice City", 60) == \
        "GTA 6 Lucia and Jason rob a bank in the craziest heist ever"
    m = {**mom("v1-g100", "v1"), "_brand": "wasted_again"}
    clip = decider.finish_clip(m, {"title": "GTA 6 discussions reveal massive cut content and future expansions 🎰",
                                   "hook_text": "h", "title_label": "CUT CONTENT"}, R)
    assert clip["title"] == "GTA 6 discussions reveal massive cut content 🎰"


def test_long_hooks_are_cut_on_a_whole_phrase():
    # Gemini wrote hooks over the 6-word limit and the plain cut burned these into the clips:
    # "Worst time to run out of" (2026-12-15-08), "Bro what is happening in GTA" (2026-12-10-13),
    # "GTA 6 on PS5 Pro has" (2026-11-18-13), "Bro is playing GTA 6 in" (2026-11-22-01)
    m = {**mom("v1-g100", "v1"), "_brand": "wasted_again"}

    def hook(text):
        return decider.finish_clip(m, {"title": "GTA 6 jet ski", "hook_text": text,
                                       "title_label": "JET SKI"}, R)["hook_text"]
    assert hook("Worst time to run out of gas") == "Worst time to run out"
    assert hook("Bro what is happening in GTA 6") == "Bro what is happening"     # never a bare "GTA"
    assert hook("GTA 6 on PS5 Pro has insane graphics") == "GTA 6 on PS5 Pro"
    assert hook("Bro is playing GTA 6 in VR") == "Bro is playing GTA 6"
    assert hook("Never trust this alligator in Vice City") == "Never trust this alligator"
    # ends before the phrase the cut broke, or at a comma; a cut question keeps its "?"
    assert hook("Lucia gets arrested in the funniest way ever") == "Lucia gets arrested"
    assert hook("Wait, he really did that, no way") == "Wait, he really did that"
    assert hook("Can he escape before the cops get him?") == "Can he escape?"
    assert hook("Is this the best car in GTA 6?") == "Is this the best car?"
    # up to 6 words: untouched, even when it ends on "this?!"
    assert hook("Grinding all day for this?!") == "Grinding all day for this?!"
    assert hook("Can he escape before time expires?") == "Can he escape before time expires?"
    # the fallback hook (the Watcher's hook idea, Gemini busy) is cut the same way
    fm = {**m, "hook_idea": "He ran out of fuel in the middle of the ocean"}
    clip = decider.finish_clip(fm, decider.fallback_text(fm), R)
    assert clip["hook_text"] == "He ran out of fuel"
    good, bad = publish_batch.build_rows({"batch_id": "2026-12-16", "clips": [clip]},
                                         {"v1-g100": {**fm, "gate_status": "ready"}}, [], S, R)
    assert bad == [], bad


def test_topic_hashtags_in_one_string_stay_separate():
    # 15 Dec: Gemini put both topic tags in one string and the clean-up glued them into
    # #GTA6RobberyFunnyGTA, #GTA6PoliceGamingFail, #GTA6GameplayViceCity (9 Dec: #GTA6MomentsGTA6Moments)
    m = {**mom("v1-g100", "v1"), "_brand": "wasted_again"}

    def tags(topic):
        return decider.finish_clip(m, {"title": "GTA 6 store robbery", "hook_text": "h", "title_label": "A B",
                                       "topic_hashtags": topic}, R)["hashtags"]
    base = "#GTA6 #GTA6Shorts #Shorts"
    assert tags(["#GTA6Robbery #FunnyGTA"]) == f"{base} #GTA6Robbery #FunnyGTA"
    assert tags(["#GTA6Moments #GTA6Moments"]) == f"{base} #GTA6Moments"
    assert tags(["#GTA6Police, #GamingFail", "#Extra"]) == f"{base} #GTA6Police #GamingFail"
    assert tags(["#gta6police", "#GTA6Police", "#Shorts #ViceCity"]) == f"{base} #gta6police #ViceCity"
    assert tags(["GTA6 Police"]) == f"{base} #GTA6Police"          # one tag's words are still joined
    assert tags([]) == base


def test_plan_tops_up_today_and_numbers_after_existing():
    moments = [mom(f"m{i}", f"v{i}", channel=f"C{i}") for i in range(10)]
    batch_rows = [{"batch_id": "2026-11-23-01", "brand": "wasted_again", "content_type": "chaos"},
                  {"batch_id": "2026-11-22-01", "brand": "neon_wanted"}]
    batch, picked = decider.plan(moments, [], [], batch_rows, S, R, NOW)
    assert batch["batch_id"] == "2026-11-23" and batch["start_index"] == 2
    brands = [p["_brand"] for p in picked]
    assert len(picked) == 10                                   # 5/brand target, only 10 moments
    assert {2} == {brands.count(b) for b in {"neon_wanted", "busted_again", "neon_getaway", "five_star_chaos"}} \
        or brands.count("wasted_again") <= 4
    assert brands.count("wasted_again") <= 4                   # already has 1 today
    assert set(brands) == {b["key"] for b in S["brands"]}      # every brand gets clips


def test_write_text_uses_gemini_or_falls_back():
    class Gem:
        def generate_json(self, parts, prompt, schema, temperature=0.4):
            assert parts == [] and "police" in prompt and "rising word" in prompt
            return {"clips": [{"n": 1, "hook_text": "h", "title_label": "A B", "title": "GTA 6 t",
                               "what_happens": "w", "topic_hashtags": [], "ig_first_line": "i"}]}, "m"
    texts, how = decider.write_text(Gem(), [mom("a", "v")], ["rising word"], "", R)
    assert texts[1]["hook_text"] == "h" and how == "m"

    class Broken:
        def generate_json(self, *a, **k):
            from lib.gemini import GeminiError
            raise GeminiError("503")
    texts, how = decider.write_text(Broken(), [mom("a", "v")], [], "", R)
    assert texts == {} and "simple text" in how


def test_rising_keywords_and_seo():
    rows = [{"phrase": "vice beach", "score": "9", "trend": "rising", "updated_at": "2026-11-23T10:00:00Z"},
            {"phrase": "old thing", "score": "20", "trend": "rising", "updated_at": "2026-11-20T10:00:00Z"},
            {"phrase": "map", "score": "5", "trend": "falling", "updated_at": "2026-11-23T10:00:00Z"}]
    assert decider.rising_keywords(rows, NOW) == ["vice beach"]
    play = [{"section": "research.seo", "rule": "DO: title.emoji in title (winners 70% vs average 40%)"},
            {"section": "research.hook", "rule": "DO: something else"}]
    assert "emoji" in decider.seo_findings(play) and "something" not in decider.seo_findings(play)


def test_credit_uses_handle_when_known():
    from agents import decider
    from agents.publish_batch import validate
    from lib.config import load_rules, load_settings
    rules, settings = load_rules(), load_settings()
    m = {"moment_id": "abc-g10", "_brand": "wasted_again", "content_type": "chaos",
         "channel_title": "Techno Gamerz", "_handle": "@TechnoGamerzOfficial", "reason": "bike crash"}
    c = decider.finish_clip(m, {"title": "GTA 6 bike crash", "hook_text": "he did NOT see that",
                                "title_label": "BIKE FAIL"}, rules)
    assert c["creator_credit"] == "@TechnoGamerzOfficial"
    assert "@TechnoGamerzOfficial (Techno Gamerz)" in c["description"]
    assert "Techno Gamerz (@TechnoGamerzOfficial on YouTube)" in c["ig_caption"]
    assert not validate(c, {"gate_status": "ready"}, [], settings, rules, "x")
    m["_handle"] = ""
    c = decider.finish_clip(m, {"title": "x"}, rules)
    assert c["creator_credit"] == "Techno Gamerz"


def test_scout_handle_of():
    from agents.scout import handle_of
    assert handle_of({"snippet": {"customUrl": "@abc"}}) == "@abc"
    assert handle_of({"snippet": {"customUrl": "abc"}}) == "@abc"
    assert handle_of({}) == ""


def test_trick_fit_is_a_small_bonus_quality_still_decides():
    cfg = load_settings()["decider"]
    base = decider.moment_score(mom("a", "v"), "", NOW, cfg)
    assert decider.moment_score({**mom("a", "v"), "trick_fit": "10"}, "", NOW, cfg) == round(base + 0.5, 3)
    assert decider.moment_score({**mom("a", "v"), "trick_fit": "1"}, "", NOW, cfg) < base
    assert decider.moment_score({**mom("a", "v"), "trick_fit": ""}, "", NOW, cfg) == base
    # a better moment that fits badly still beats a worse moment that fits perfectly
    assert decider.moment_score({**mom("a", "v", quality=9), "trick_fit": "1"}, "", NOW, cfg) > \
        decider.moment_score({**mom("b", "v", quality=8), "trick_fit": "10"}, "", NOW, cfg)


def test_decider_waits_minutes_for_a_busy_gemini(tmp_path):
    # 21, 22, 24 Nov and 7 Dec: every model answered 503 for over a minute, the Decider gave up after one
    # 45 s wait and the day's whole batch got the simple fallback text. Now it tries again after each of
    # settings gemini.decider.busy_waits_seconds before falling back.
    from lib import gemini
    from lib.gemini import Usage
    waits, t, n = [], [0.0], []

    def sleep(s):
        waits.append(s)
        t[0] += s

    def post(url, body, key):
        n.append(url)
        if len(n) <= 6:
            raise gemini.Unavailable("503 UNAVAILABLE: This model is currently experiencing high demand.")
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({"clips": [
            {"n": 1, "hook_text": "This bike had other plans", "title_label": "BIKE FAIL",
             "title": "GTA 6 wheelie fail 💀", "what_happens": "GTA 6 wheelie ends in a crash",
             "topic_hashtags": ["GTA6Bike"], "ig_first_line": "GTA 6 wheelie fail 💀"}]})}]}}]}
    gem = decider.make_gemini(S, api_key="K", usage=Usage(tmp_path / "u.json"), http_post=post,
                              sleep=sleep, clock=lambda: t[0])
    texts, how = decider.write_text(gem, [mom("a", "v")], [], "", R)
    assert texts[1]["title"] == "GTA 6 wheelie fail 💀" and "simple text" not in how
    assert [w for w in waits if w > 12] == [45, 120, 300]        # (12 s = request pacing)
    assert sum(S["gemini"]["decider"]["busy_waits_seconds"]) >= 10 * 60


def test_fallback_text_reads_like_a_title():
    # 7 Dec (Gemini busy): "GTA 6 The streamer does a wheelie on a bike in GTA 6", "GTA 6 The streamer
    # imagines what a real life person would", Instagram "... wiping out an NPC sitting on a"
    def title(reason):
        m = {**mom("v1-g100", "v1"), "reason": reason, "_brand": "wasted_again"}
        return decider.finish_clip(m, decider.fallback_text(m), R)
    c = title("The streamer does a wheelie on a bike in GTA 6 and immediately crashes hard into the asphalt.")
    assert c["title"] == "GTA 6 streamer does a wheelie on a bike"
    assert c["description"].startswith("The streamer does a wheelie on a bike in GTA 6 and")   # no "GTA 6:" twice
    c = title("The streamer imagines what a real life person would look like sneaking around a military base.")
    assert c["title"].lower().count("gta 6") == 1 and not c["title"].endswith("would")
    assert title("The streamer books an Uber in GTA 6 and is shocked to see the price is $436.")["title"] == \
        "GTA 6 streamer books an Uber"
    assert title("While swimming in the ocean, the player spots a group of dolphins jumping out of the water.")[
        "title"] == "GTA 6 player spots a group of dolphins jumping out"
    assert title("Best GTA 6 easter egg found under the pier")["title"] == "Best GTA 6 easter egg found under the pier"
    assert title("")["title"] == "GTA 6 moment"
    for reason in ("The player flips their taxi over a hill and receives a ride cancellation notification.",
                   "A convenience store clerk is so impressed by the vintage gun used to rob him that he refuses"):
        c = title(reason)
        good, bad = publish_batch.build_rows({"batch_id": "2026-12-07", "clips": [c]},
                                             {"v1-g100": {**mom("v1-g100", "v1"), "reason": reason}}, [], S, R)
        assert bad == [], bad
        assert c["title"].lower().startswith("gta 6 ") and not c["title"].lower().startswith("gta 6 the ")
    # the Instagram first line is cut on a whole phrase too (Gemini's or the fallback's)
    m = {**mom("v1-g100", "v1"), "_brand": "wasted_again"}
    ig = decider.finish_clip(m, {"title": "GTA 6 bike fail", "ig_first_line":
                                 "GTA 6 The player speeds on a bicycle, hits a curb, and flips violently into a "
                                 "hedge while wiping out an NPC sitting on a bench."}, R)["ig_caption"].split("\n")[0]
    assert ig == "GTA 6 The player speeds on a bicycle, hits a curb, and flips violently into a hedge"
