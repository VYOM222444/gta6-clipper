from agents.render_batch import cleanup_posted


def test_cleanup_posted_deletes_video_text_and_debug(tmp_path):
    files = ["2026-11-29/wasted_again/2026-11-29-01.mp4", "2026-11-29/wasted_again/2026-11-29-01.txt",
             "_debug/2026-11-29/2026-11-29-01.jpg", "_debug/2026-11-29/2026-11-29-01.ass.txt",
             "2026-11-29/neon_wanted/2026-11-29-02.mp4", "2026-11-29/neon_wanted/2026-11-29-03.mp4",
             "cookies.txt"]
    for f in files:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    posted = [{"batch_id": "2026-11-29-01"}, {"batch_id": "2026-11-29-01"}, {"batch_id": "2026-11-29-03"}]
    assert cleanup_posted(tmp_path, posted, keep=["2026-11-29-03"]) == 4
    left = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
    assert left == ["2026-11-29/neon_wanted/2026-11-29-02.mp4", "2026-11-29/neon_wanted/2026-11-29-03.mp4",
                    "cookies.txt"]


def test_cleanup_nothing_posted(tmp_path):
    (tmp_path / "a").mkdir()
    assert cleanup_posted(tmp_path, []) == 0


def test_unposted_older_than_7_days_deleted(tmp_path):
    from datetime import date
    for f in ["2026-11-20/a/2026-11-20-05.mp4", "2026-11-25/a/2026-11-25-05.mp4", "_debug/2026-11-20/2026-11-20-05.jpg"]:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    assert cleanup_posted(tmp_path, [], unposted_days=7, today=date(2026, 11, 29)) == 2
    assert (tmp_path / "2026-11-25/a/2026-11-25-05.mp4").exists()


def test_cleanup_also_finds_the_clips_folder(tmp_path):
    for f in ["clips/2026-12-04/a/2026-12-04-01.mp4", "clips/2026-12-04/a/2026-12-04-01.txt",
              "clips/_debug/2026-12-04/2026-12-04-01.jpg", "clips/2026-12-04/a/2026-12-04-02.mp4", "cookies.txt"]:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    assert cleanup_posted(tmp_path, [{"batch_id": "2026-12-04-01"}]) == 3
    assert (tmp_path / "clips/2026-12-04/a/2026-12-04-02.mp4").exists() and (tmp_path / "cookies.txt").exists()
