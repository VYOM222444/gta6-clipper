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
    got = styles.pick_new(rows, {"c"}, top_n=3, per_run=10)
    assert [r["video_id"] for r in got] == ["b", "a"]          # top 3 = b, c, a; c studied; e has no url
    assert got[0]["views"] == "7000"
    assert len(styles.pick_new(rows, set(), top_n=100, per_run=1)) == 1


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
    ss = FakeSpreadsheet([FakeWorksheet("Research", [["video_id", "url", "views", "title"],
                                                     ["v1", "https://youtube.com/shorts/v1", "900", "a"],
                                                     ["v2", "https://youtube.com/shorts/v2", "100", "b"]])])
    monkeypatch.setattr(sl.sheets, "get_client", lambda: None)
    monkeypatch.setattr(sl.sheets, "open_sheet", lambda c, i: ss)
    monkeypatch.setattr(sl, "download", lambda url, path, js=None: "Sign in to confirm you're not a bot" if "v2" in url
                        else (path.write_bytes(b"x"), "")[1])
    monkeypatch.setattr(sl.styles, "measure", lambda path, folder, vid: {"duration_s": 20, "cuts_per_10s": 3.0,
                                                                         "zooms": 1, "shakes": 0, "freezes": 0, "sound_hits": 2})
    monkeypatch.setenv("CLIPPER_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("CLIPPER_STYLES", "5")
    assert sl.main() == 0
    rows = {r["video_id"]: r for r in ss.worksheet("Styles").get_all_records()}
    assert rows["v1"]["status"] == "studied" and str(rows["v1"]["cuts_per_10s"]) == "3.0"
    assert rows["v2"]["status"].startswith("download_failed")
    assert ss.worksheet("Styles").row_values(1) == TABS["Styles"]
