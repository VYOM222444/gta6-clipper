import json
import shutil
import subprocess

import numpy as np
import pytest

from agents import style_learner as sl
from lib import styles


def rr(vid, views, fmt=""):
    return {"video_id": vid, "url": f"https://youtube.com/shorts/{vid}", "views": str(views),
            "features": json.dumps({"format": fmt}) if fmt else ""}


def test_pick_new_top_by_views_skips_studied_and_dupes():
    rows = [rr("a", 100), rr("b", 5000), rr("c", 300), rr("b", 7000), rr("d", 50), {"video_id": "e", "views": "9e9"}]
    got = styles.pick_new(rows, {"c"}, top_n=3, per_run=10, formats=None)
    assert [r["video_id"] for r in got] == ["b", "a"]          # top 3 = b, c, a; c studied; e has no url
    assert got[0]["views"] == "7000"
    assert len(styles.pick_new(rows, set(), top_n=100, per_run=1, formats=None)) == 1


def test_pick_new_only_our_formats():
    rows = [rr("skit", 9_000_000, "skit_irl"), rr("s", 50_000, "stream_clip"), rr("u", 80_000),
            {"video_id": "old", "url": "x", "views": "60000", "features": json.dumps({"facecam": True})}]
    assert [r["video_id"] for r in styles.pick_new(rows, set())] == ["old", "s"]


def test_fmt_of():
    assert styles.fmt_of(rr("a", 1, "stream_clip")) == "stream_clip"
    assert styles.fmt_of({"features": "not json"}) == ""


def test_cuts_from_diffs_finds_jumps_not_motion():
    d = np.full(90, 3.0)
    d[29] = 40          # hard cut at 1.0 s
    d[60:66] = 20       # steady fast motion: no cut
    d[75] = 30          # cut at 2.53 s
    assert styles.cuts_from_diffs(d, 30) == [1.0, 2.53]


def test_freeze_spans():
    d = np.r_[np.full(10, 5.0), np.zeros(15), np.full(10, 5.0)]
    assert styles.freeze_spans(d, 30) == [(0.33, 0.83)]


def test_shake_spans_needs_back_and_forth():
    moves = [(0, 0)] * 10 + [(4, 0), (-4, 0)] * 6 + [(0, 0)] * 10 + [(3, 0)] * 10   # pan right != shake
    sp = styles.shake_spans(moves, 30)
    assert len(sp) == 1 and 0.3 <= sp[0][0] <= 0.4 and sp[0][1] <= 0.75


def test_zoom_spans_detects_zoom_in_and_out():
    rng = np.random.default_rng(1)
    base = np.kron(rng.uniform(0, 255, (40, 24)), np.ones((4, 4))).astype(np.float32)
    zin = [styles.zoom_by(base, 1 + 0.04 * i) for i in range(8)]
    zout = zin[::-1]
    still = [base] * 6
    frames = np.array(still + zin + still + zout)
    sp = styles.zoom_spans(frames, 10, step=1)
    kinds = [k for _, _, k in sp]
    assert "in" in kinds and "out" in kinds
    assert styles.zoom_spans(np.array(still * 3), 10, step=1) == []


def test_sound_hits_and_loud_share():
    rms = np.r_[np.full(40, 0.05), [0.6, 0.6], np.full(40, 0.05), [0.4], np.full(20, 0.05)]
    assert styles.sound_hits(rms) == [2.0, 4.1]
    assert styles.sound_hits(np.zeros(50)) == []
    assert 0 < styles.loud_share(rms) <= 1


def test_summary_numbers():
    s = styles.summary(20.0, [1.0, 2.0, 3.0, 4.0], [(5, 6)], [], [(7, 8, "in")], [1.5], 0.7)
    assert s["cuts_per_10s"] == 2.0 and s["first_cut_s"] == 1.0 and s["zoom_times"] == "7+"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_measure_real_clip(tmp_path):
    """3 s still + hard cut + 1.2 s held frame + a loud beep at 4 s."""
    v = tmp_path / "t.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=360x640:r=30:d=2",
                    "-f", "lavfi", "-i", "mandelbrot=s=360x640:r=30", "-f", "lavfi",
                    "-i", "aevalsrc='0.05*sin(2*PI*220*t)+if(between(t,4,4.1),0.9*sin(2*PI*900*t),0)':d=5",
                    "-filter_complex", "[1:v]trim=0:1.2,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=1.8[b];"
                    "[0:v][b]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a", "-t", "5", str(v)], check=True)
    m = styles.measure(v, tmp_path / "g", "t")
    assert m["cuts"] >= 1 and abs(m["first_cut_s"] - 2.0) < 0.1
    assert m["freezes"] >= 1
    assert "4.0" in m["hit_times"] or "4.05" in m["hit_times"]
    assert "t_hook.jpg" in m["grids"] and (tmp_path / "g" / "t_all1.jpg").exists()


def test_main_writes_styles_tab(monkeypatch, tmp_path):
    from tests.fakes import FakeSpreadsheet, FakeWorksheet
    from lib.schema import TABS
    feat = json.dumps({"format": "stream_clip"})
    ss = FakeSpreadsheet([FakeWorksheet("Research", [["video_id", "url", "views", "title", "features"],
                                                     ["v1", "https://youtube.com/shorts/v1", "900", "a", feat],
                                                     ["v2", "https://youtube.com/shorts/v2", "100", "b", feat]])])
    monkeypatch.setattr(sl.sheets, "get_client", lambda: None)
    monkeypatch.setattr(sl.sheets, "open_sheet", lambda c, i: ss)
    monkeypatch.setattr(sl, "download", lambda url, path, js=None: "Sign in to confirm you're not a bot" if "v2" in url
                        else (path.write_bytes(b"x"), "")[1])
    monkeypatch.setattr(sl.styles, "measure", lambda path, folder, vid: {"duration_s": 20, "cuts_per_10s": 3.0,
                                                                         "zooms": 1, "shakes": 0, "freezes": 0, "sound_hits": 2})
    monkeypatch.setattr(sl.styles, "song_from_info", lambda info: ("Every Little Thing", "8lanco"))
    monkeypatch.setenv("CLIPPER_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("CLIPPER_STYLES", "5")
    assert sl.main() == 0
    rows = {r["video_id"]: r for r in ss.worksheet("Styles").get_all_records()}
    assert rows["v1"]["status"] == "studied" and str(rows["v1"]["cuts_per_10s"]) == "3.0"
    assert rows["v2"]["status"].startswith("download_failed")
    assert ss.worksheet("Styles").row_values(1) == TABS["Styles"]
    assert rows["v1"]["song"] == "Every Little Thing"
    sounds = ss.worksheet("Sounds").get_all_records()
    assert [r["song"] for r in sounds] == ["Every Little Thing"]
    assert ss.worksheet("Hooks").row_values(1) == TABS["Hooks"]


# --- pieces 2-4 -------------------------------------------------------------------------------

def test_song_from_info():
    assert styles.song_from_info({"track": "Every Little Thing", "artists": ["8lanco"]}) == ("Every Little Thing", "8lanco")
    assert styles.song_from_info({"description": "crazy clip\n♫ Song: Murder In My Mind - Kordhell\n#gta6"}) == \
        ("Murder In My Mind", "Kordhell")
    assert styles.song_from_info({"description": "Music: Metamorphosis by INTERWORLD"}) == ("Metamorphosis", "INTERWORLD")
    assert styles.song_from_info({"description": "subscribe for more #gta6"}) == ("", "")
    assert styles.song_from_info(None) == ("", "")


def test_sounds_from_styles_ranks_by_uses_and_views():
    rows = [{"song": "A", "song_artist": "x", "views": "1000000", "url": "u1"},
            {"song": "a ", "song_artist": "X", "views": "5000", "url": "u2"},
            {"song": "B", "song_artist": "", "views": "9000000", "url": "u3"},
            {"song": "", "views": "1"}]
    s = styles.sounds_from_styles(rows, "now")
    assert [x["song"] for x in s] == ["A", "B"]
    assert s[0]["uses"] == 2 and s[0]["example_url"] == "u1" and s[0]["source"] == "auto"


def test_music_pick_owner_songs_and_stable():
    rows = [{"song": "Auto1", "artist": "x", "score": "9", "source": "auto"},
            {"song": "Mine", "artist": "", "score": "", "source": "owner"}]
    picks = {styles.music_pick(rows, f"2026-12-01-{i:02d}") for i in range(20)}
    assert picks == {"Auto1 - x", "Mine"}
    assert styles.music_pick(rows, "id") == styles.music_pick(rows, "id")
    assert styles.music_pick([], "id") == ""


def test_hooks_from_research():
    rows = [{"video_id": "a", "views": "500", "url": "ua", "features": json.dumps({"hook_text_on_screen": "HE DID WHAT", "hook_text_kind": "reaction"})},
            {"video_id": "b", "views": "900", "features": json.dumps({"hook_text_on_screen": "none"})},
            {"video_id": "c", "views": "800", "features": json.dumps({"hook_text_on_screen": "NEVER do this in GTA 6"})},
            {"video_id": "d", "views": "1", "features": "bad"}]
    h = styles.hooks_from_research(rows, "now")
    assert [x["video_id"] for x in h] == ["c", "a"] and h[1]["hook_kind"] == "reaction"


def test_energy_curve_and_shape():
    fps, frame = 30, styles.FRAME
    diffs = np.r_[np.full(60, 15.0), np.full(120, 1.0)]          # busy first 2 s, then calm
    rms = np.r_[np.full(40, 0.5), np.full(80, 0.02)]
    c = styles.energy_curve(diffs, fps, rms, [0.5, 1.5], 6.0, frame)
    assert len(c) == 6 and c[0] >= 7 and c[-1] <= 1
    info = styles.energy_info(c)
    assert info["energy_shape"] == "front_loaded" and info["energy_peak_s"] in (0, 1) and info["hook_energy"] >= 7
    assert styles.energy_info([1, 1, 2, 5, 8, 9])["energy_shape"] == "build_up"


def test_ending_types():
    rng = np.random.default_rng(2)
    a, b = rng.uniform(0, 255, (20, 12)), rng.uniform(0, 255, (20, 12))
    loop = np.array([a] * 5 + [b] * 20 + [a])
    assert styles.ending_type(loop, 10, styles.frame_diffs(loop), np.zeros(0), 2.6, 1.0)[0] == "loop"
    dark = np.array([a] * 5 + [b] * 20 + [b * 0.1])
    assert styles.ending_type(dark, 10, styles.frame_diffs(dark), np.zeros(0), 2.6, 1.0)[0] == "fade_out"
    moving = np.array([rng.uniform(0, 255, (20, 12)) for _ in range(40)])
    d = styles.frame_diffs(moving)
    assert styles.ending_type(moving, 10, d, np.zeros(0), 4.0, 3.0) == ("cut_on_payoff", 1.0)
    assert styles.ending_type(moving, 10, d, np.zeros(0), 4.0, 1.0)[0] == "runs_on"


def test_post_text_music_idea():
    from lib import render
    assert "MUSIC IDEA" in render.post_text({"brand": "x"}, "Song - Artist")
    assert "MUSIC IDEA" not in render.post_text({"brand": "x"})
