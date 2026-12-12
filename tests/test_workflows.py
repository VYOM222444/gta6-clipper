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


def run_guard(tmp_path, name, event, from_trigger, hours_ago=None, runs=None, fail_runs=0, fail_jobs=0,
              log=None):
    """Run the real guard script with a fake `gh`. `runs` = the earlier runs, newest first, as
    (event, hours ago its real job started[, conclusion (default success)[, listed (default True)]]);
    default: one scheduler run `hours_ago` ago. `listed` False = a successful run GitHub's
    `runs?status=success` list leaves out (10 Dec). The run being checked comes first, in progress.
    The fake answers the runs list through jq with the guard's own `-q` filter, like gh does; its
    first `fail_runs` runs-list calls and first `fail_jobs` jobs calls fail like GitHub's HTTP 502.
    `sleep` is faked too. The script's stdout is appended to `log` (a list) if given."""
    runs = runs if runs is not None else [("workflow_dispatch", hours_ago)]
    runs = [tuple(r) + ("success", True)[len(r) - 2:] for r in runs]
    script = guard_script(name).replace("${{ github.event_name }}", event) \
        .replace("${{ inputs.from_trigger }}", from_trigger)
    now = datetime.now(timezone.utc)
    current = {"id": 999, "event": event, "status": "in_progress", "conclusion": None}
    listed = [{"id": i + 1, "event": ev, "status": "completed", "conclusion": c}
              for i, (ev, _, c, _) in enumerate(runs)]
    fake_runs = json.dumps({"workflow_runs": [current] + listed})
    # what GitHub's `?status=success` list answers: successful runs only, minus the ones it leaves out
    fake_filtered = json.dumps({"workflow_runs": [r for r, (_, _, c, shown) in zip(listed, runs)
                                                  if c == "success" and shown]})
    started = {f"FAKE_STARTED_{i + 1}": (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
               for i, (_, h, _, _) in enumerate(runs)}
    fake_dir = tmp_path / "fake"           # call counters, fresh for every run
    shutil.rmtree(fake_dir, ignore_errors=True)
    fake_dir.mkdir()
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\n'
                  '# fake `gh api <url> -q <filter>`\n'
                  'case "$2" in */jobs) kind=jobs ;; *) kind=runs ;; esac\n'
                  'n=$(cat "$FAKE_DIR/$kind" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$FAKE_DIR/$kind"\n'
                  'eval "fail=\\$FAKE_FAIL_$kind"\n'
                  'if [ "$n" -le "${fail:-0}" ]; then echo "gh: Server Error (HTTP 502)" >&2; exit 1; fi\n'
                  'case "$kind" in\n'
                  '  jobs) id=${2%/jobs}; id=${id##*/}; eval "echo \\"\\$FAKE_STARTED_$id\\"" ;;\n'
                  '  *) data=$FAKE_RUNS; case "$2" in *status=success*) data=$FAKE_RUNS_FILTERED ;; esac\n'
                  '     printf "%s" "$data" | jq -r "$4" ;;\n'
                  'esac\n')
    gh.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text('#!/bin/sh\necho "$1" >> "$FAKE_DIR/sleeps"\n')
    sleep.chmod(0o755)
    out = tmp_path / "output"
    out.write_text("")
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
           "GITHUB_OUTPUT": str(out), "GITHUB_REPOSITORY": "owner/repo", "FAKE_RUNS": fake_runs,
           "FAKE_RUNS_FILTERED": fake_filtered, "FAKE_DIR": str(fake_dir), "FAKE_FAIL_runs": str(fail_runs), "FAKE_FAIL_jobs": str(fail_jobs),
           **started}
    p = subprocess.run(["bash", "-e", "-c", script], env=env, check=True, capture_output=True, text=True)
    if log is not None:
        log.append(p.stdout)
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


@needs_bash_jq
@pytest.mark.parametrize("name", ["scout.yml", "watcher.yml", "researcher.yml", "decider.yml"])
def test_guard_survives_a_github_api_502(tmp_path, name):
    # 4 Dec 01:05 UTC: GitHub answered the Scout guard's jobs call with HTTP 502, the step died (bash -e),
    # the guard job failed and the scheduler's Scout run was skipped: no Tracker / Signals / Watcher /
    # Gatekeeper for 12 h. A failed call is now tried again and the guard still sees the run 1 h ago ...
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", 1, fail_jobs=1) == "skip=true"
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", 1, fail_runs=2) == "skip=true"
    # ... and if GitHub keeps failing, the job runs anyway: a double run costs a little quota, a
    # skipped one a whole cycle
    log = []
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", 1, fail_jobs=99, log=log) == "skip=false"
    assert "running anyway" in log[0]
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", 1, fail_runs=99) == "skip=false"
    # without trouble nothing changes
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", 1) == "skip=true"
    assert (tmp_path / "fake" / "sleeps").exists() is False


@needs_bash_jq
@pytest.mark.parametrize("name,hours", [("scout.yml", 5), ("watcher.yml", 2), ("researcher.yml", 20),
                                        ("decider.yml", 20)])
def test_guard_sees_runs_missing_from_githubs_success_list(tmp_path, name, hours):
    # 10 Dec: GitHub's `runs?status=success` list left out successful runs (~2% of them): Scout's 19:05 UTC
    # run, so the 23:26 backup cron ran a chain 4.4 h after it, and the Decider's 13:29 UTC run, so that
    # day's backup cron, delivered 17 h late (06:13 UTC 11 Dec), made an early 7-clip batch at 11:43 IST.
    # The guards now list every run and keep the successful ones themselves.
    left_out = [("workflow_dispatch", hours / 2, "success", False), ("workflow_dispatch", hours + 3)]
    assert run_guard(tmp_path, name, "schedule", "", runs=left_out) == "skip=true"
    scheduler = [("workflow_dispatch", hours / 4, "success", False), ("workflow_dispatch", hours + 3)]
    assert run_guard(tmp_path, name, "workflow_dispatch", "1", runs=scheduler) == "skip=true"
    # a failed run still doesn't count, nor does the run being checked (in progress)
    failed = [("workflow_dispatch", hours / 2, "failure"), ("workflow_dispatch", hours + 3)]
    assert run_guard(tmp_path, name, "schedule", "", runs=failed) == "skip=false"
    assert run_guard(tmp_path, name, "schedule", "", runs=[]) == "skip=false"


def test_chain_starts_retry_a_github_api_502():
    # The same 502 on a chain start (Scout -> Tracker -> Signals -> Watcher -> Gatekeeper, the next deep
    # Researcher run) would stop the chain until the next scheduler start: every start is tried 3 times.
    starts = 0
    for wf in sorted(WF.glob("*.yml")):
        for job, block in jobs(wf.name).items():
            for step in re.split(r"\n      - ", block):
                if "/dispatches" in step or "gh workflow run" in step:
                    starts += 1
                    assert re.search(r"for i in 1 2 3; do\n\s+gh (api -X POST|workflow run) .* && exit 0\n"
                                     r"\s+sleep \d+\n\s+done\n\s+exit 1", step), (wf.name, job, step[:90])
    assert starts == 6


def test_decider_timeout_covers_its_gemini_waits():
    # The Decider waits up to sum(busy_waits_seconds) for a busy Gemini: the job must not be killed first.
    settings = json.loads((WF.parent.parent / "config" / "settings.json").read_text(encoding="utf-8"))
    waits = settings["gemini"]["decider"]["busy_waits_seconds"]
    minutes = int(re.search(r"timeout-minutes: (\d+)", jobs("decider.yml")["decide"]).group(1))
    assert minutes * 60 >= sum(waits) + 5 * 60, (minutes, waits)
