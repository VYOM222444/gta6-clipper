"""Workflow wiring: the chain Scout -> Tracker -> Signals -> Watcher and the guards."""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def text(name):
    return (WF / name).read_text(encoding="utf-8")


def test_chain_targets_exist_and_link_in_order():
    chain = {"scout.yml": "tracker.yml", "tracker.yml": "signals.yml", "signals.yml": "watcher.yml",
             "watcher.yml": "gatekeeper.yml"}
    for src, dst in chain.items():
        assert f"actions/workflows/{dst}/dispatches" in text(src), src
        assert (WF / dst).exists()
        assert "actions: write" in text(src)


def test_scheduled_workflows_have_a_guard():
    for name, job in [("scout.yml", "scout"), ("watcher.yml", "watch"), ("researcher.yml", "research"),
                      ("decider.yml", "decide")]:
        t = text(name)
        assert "cron:" in t and "  guard:" in t and f'.name=="{job}"' in t, name
        assert re.search(rf"  {job}:\n    needs: guard\n    if: needs.guard.outputs.skip != 'true'", t), name
        assert "from_trigger" in t and "actions: read" in t or "actions: write" in t


def test_chained_workflows_have_no_cron():
    for name in ("tracker.yml", "signals.yml", "gatekeeper.yml"):
        assert "cron:" not in text(name) and "workflow_dispatch:" in text(name)


def jobs(name):
    """{job name: its text} for one workflow file (the 2-space keys under `jobs:`)."""
    t = text(name)
    out, cur = {}, None
    for line in t[t.index("\njobs:\n") + 7:].splitlines():
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if m:
            cur = m.group(1)
            out[cur] = ""
        elif cur:
            out[cur] += line + "\n"
    return out


def test_jobs_that_commit_check_out_the_latest_main():
    # A run that waited behind another one (concurrency group) otherwise checks out the commit from
    # when it was started: it reads an old Gemini counter / old snapshots and its own commit is then
    # dropped as "already applied" or conflicts (27-28 Nov: real Researcher usage ~2x its counter).
    checkout = re.compile(r"uses: actions/checkout@v4\n\s+with:\n\s+ref: \$\{\{ github\.ref_name \}\}")
    for name in ("researcher.yml", "watcher.yml", "decider.yml", "tracker.yml"):
        committing = {j: b for j, b in jobs(name).items() if "git push" in b}
        assert committing, name
        for job, block in committing.items():
            assert checkout.search(block), (name, job)


def test_tracker_saves_snapshots_before_the_posts_stats_step():
    # 2 Dec 01:06 UTC: the posts-stats step crashed (YouTube dropped a connection) and the snapshot
    # commit after it was skipped, so that run's 108 snapshots never reached data/snapshots.csv.
    track = jobs("tracker.yml")["track"]
    snap = track.index("name: Snapshot tracked videos")
    save = track.index("name: Save snapshots to repo")
    stats = track.index("name: Refresh YouTube numbers of our own posts")
    assert snap < save < stats
    assert "if: always()" in track[stats:track.index("run: python -m agents.log_posts stats")]


def test_next_deep_run_starts_only_after_the_counter_is_pushed():
    deep = jobs("researcher.yml")["research-deep"]
    save, start = deep.index("name: Save Gemini call counter"), deep.index("name: Start the next deep run")
    assert save < start
    assert "if: success() && hashFiles('data/.deep_continue') != ''" in deep[start:]


def guard_script(name):
    """The bash `run: |` script of a workflow's guard job, de-indented."""
    block = jobs(name)["guard"]
    m = re.search(r"\n( +)run: \|\n", block)
    indent = len(m.group(1)) + 2
    lines = []
    for line in block[m.end():].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        lines.append(line[indent:])
    return "\n".join(lines) + "\n"


def run_guard(tmp_path, name, event, from_trigger, hours_ago=None, runs=None):
    """Run the real guard script with a fake `gh`. `runs` = the earlier successful runs, newest
    first, as (event, hours ago its real job started); default: one scheduler run `hours_ago` ago.
    The fake answers the runs list through jq with the guard's own `-q` filter, like gh does."""
    runs = runs if runs is not None else [("workflow_dispatch", hours_ago)]
    script = guard_script(name).replace("${{ github.event_name }}", event) \
        .replace("${{ inputs.from_trigger }}", from_trigger)
    now = datetime.now(timezone.utc)
    fake_runs = json.dumps({"workflow_runs": [{"id": i + 1, "event": ev} for i, (ev, _) in enumerate(runs)]})
    started = {f"FAKE_STARTED_{i + 1}": (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
               for i, (_, h) in enumerate(runs)}
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\n'
                  '# fake `gh api <url> -q <filter>`\n'
                  'case "$2" in\n'
                  '  */jobs) id=${2%/jobs}; id=${id##*/}; eval "echo \\"\\$FAKE_STARTED_$id\\"" ;;\n'
                  '  *) printf "%s" "$FAKE_RUNS" | jq -r "$4" ;;\n'
                  'esac\n')
    gh.chmod(0o755)
    out = tmp_path / "output"
    out.write_text("")
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
           "GITHUB_OUTPUT": str(out), "GITHUB_REPOSITORY": "owner/repo", "FAKE_RUNS": fake_runs, **started}
    subprocess.run(["bash", "-e", "-c", script], env=env, check=True, capture_output=True, text=True)
    return out.read_text().strip()


needs_bash_jq = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("jq") is None,
                                   reason="needs bash and jq")


@needs_bash_jq
def test_decider_backup_cron_does_not_make_a_morning_batch(tmp_path):
    # 1 Dec: GitHub delivered the 12:53 UTC backup cron at 03:15 UTC next day, 14 h after the
    # scheduler's evening run; the old 10 h guard let it make the day's batch at 08:45 IST (and it was
    # 14 min short of making the guard skip that evening's scheduler run).
    assert run_guard(tmp_path, "decider.yml", "schedule", "", 14) == "skip=true"
    assert run_guard(tmp_path, "decider.yml", "schedule", "", 25) == "skip=false"   # scheduler missed a day
    # the scheduler (from_trigger) keeps its 10 h guard; the manual button always runs
    assert run_guard(tmp_path, "decider.yml", "workflow_dispatch", "1", 10.2) == "skip=false"
    assert run_guard(tmp_path, "decider.yml", "workflow_dispatch", "1", 3) == "skip=true"
    assert run_guard(tmp_path, "decider.yml", "workflow_dispatch", "", 0.5) == "skip=false"


@needs_bash_jq
def test_late_backup_cron_does_not_block_the_evening_scheduler_run(tmp_path):
    # 2 Dec: GitHub delivered 1 Dec's 12:53 UTC cron at 11:21 UTC, 22 h after the scheduler's run (so
    # the 20 h cron guard let it make the batch: 11 clips at 16:51 IST); at 13:29 UTC the scheduler's
    # start saw that run "2 h ago" and skipped, so the evening top-up with fresh moments never ran.
    cron_then_scheduler = [("schedule", 2.1), ("workflow_dispatch", 24)]
    assert run_guard(tmp_path, "decider.yml", "workflow_dispatch", "1", runs=cron_then_scheduler) == "skip=false"
    # a second scheduler start the same evening is still skipped (cron runs or not)
    twice = [("workflow_dispatch", 0.5), ("schedule", 2.1), ("workflow_dispatch", 24)]
    assert run_guard(tmp_path, "decider.yml", "workflow_dispatch", "1", runs=twice) == "skip=true"
    # the cron still looks at every run: no second batch from it after the scheduler's or its own
    assert run_guard(tmp_path, "decider.yml", "schedule", "", runs=[("schedule", 3)]) == "skip=true"
    assert run_guard(tmp_path, "decider.yml", "schedule", "", runs=[("workflow_dispatch", 19)]) == "skip=true"
