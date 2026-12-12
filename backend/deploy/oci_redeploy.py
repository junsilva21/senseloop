"""Deploy a verified OCI field-test commit to the existing API and analysis units."""

import argparse
import fcntl
import hashlib
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from deploy import oci_field_test as field


PREVIOUS_RELEASE = "c05809b765687c0fab60980fafdf8a3c4a553dbc"
HELPER_HASHES = {
    "8155475e242cf9f3cfe6c9f6ce3bae4326b8d797387f1e959f050588b7285541",
    "8e949f489295f88eb511d4f09816dafaad24b90053c77dffea51b27102373e2f",
}
API_AND_ANALYSIS = (field.API, field.ANALYSIS)
IDLE_UNITS = (
    field.HISTORY, "senseloop-map-worker.service",
    "senseloop-temperature-review.service", "senseloop-temperature-review.timer",
)


def log(*args):
    try:
        print(*args, flush=True)
    except OSError:
        pass


def run(*args, timeout=45):
    completed = subprocess.run(args, cwd=field.ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=timeout)
    label = "Python preflight" if args[0] == str(field.PYTHON) else " ".join(args[:3])
    field.require(completed.returncode == 0, f"{label} failed ({completed.returncode})")
    return completed.stdout.strip()


def active_state(unit):
    result = subprocess.run(
        ["systemctl", "show", "-p", "LoadState", "-p", "ActiveState", unit],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    properties = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if properties.get("LoadState") == "not-found":
        return "inactive"
    field.require(result.returncode == 0 and "ActiveState" in properties, f"Cannot inspect {unit}")
    return properties["ActiveState"]


def require_idle_units():
    for unit in IDLE_UNITS:
        state = active_state(unit)
        field.require(state == "inactive", f"{unit} is {state}")


def check_services():
    for unit in API_AND_ANALYSIS:
        field.require(active_state(unit) == "active", f"{unit} is not active")
        field.running_config(unit)
    field.ready()
    require_idle_units()


def check_database():
    with closing(field.open_readonly(field.DB)) as db:
        field.check_idle(db)
        has_attempts = db.execute("SELECT 1 FROM sqlite_master WHERE name='attempts' AND type='table'").fetchone()
        if has_attempts:
            pending = db.execute("""SELECT 1 FROM attempts WHERE status IN ('ACTIVE','SUBMISSION_GRACE')
                AND json_extract(snapshot,'$.completionReceipt.receivedAt') IS NOT NULL LIMIT 1""").fetchone()
            field.require(not pending, "A completion receipt is still pending")


def make_backup():
    sources = [field.DB]
    receipts = field.DB.with_name(field.DB.name + ".receipts") / "pending.sqlite3"
    if receipts.exists():
        sources.append(receipts)
    required = 128 * 1024**2
    for source in sources:
        with closing(field.open_readonly(source)) as db:
            required += db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    field.require(shutil.disk_usage(field.DATA).free > required, "Insufficient backup space")
    directory = Path(tempfile.mkdtemp(prefix="before-field-release-", dir=field.DATA))
    for source in sources:
        destination = directory / source.relative_to(field.DATA)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with closing(field.open_readonly(source)) as original, closing(sqlite3.connect(destination)) as saved:
            original.backup(saved, pages=512)
            field.require(saved.execute("PRAGMA quick_check").fetchall() == [("ok",)],
                          "SQLite backup integrity check failed")
    log("BACKUP_OK", directory)


def check_release_code():
    # Run in a fresh Python process with backend imports resolved from the checked-out tree.
    run(str(field.PYTHON), "-B", "-c", """
import sys
from datetime import timedelta
from inspect import signature
sys.path.insert(0, 'backend')
import main, analysis_recheck_worker, raw_retention_cleanup, direct_sync_worker, history_client
assert direct_sync_worker.MAX_WINDOW == timedelta(days=7)
assert direct_sync_worker.MIN_POLL_SECONDS >= 3600
assert history_client.MIN_HISTORY_REQUEST_INTERVAL_SECONDS >= 5
assert signature(history_client.HistoryClient.fetch_page).parameters['limit'].default == 5000
assert any(getattr(route, 'path', None) == '/api/v1/attempts/{sessionId}/research-upload-status' for route in main.app.routes)
""")
    run(str(field.PYTHON), "-B", "-c", """
import sys
from contextlib import closing
from pathlib import Path
sys.path.insert(0, 'backend')
from analysis_policy import require_policy
from deploy.oci_field_test import open_readonly
with closing(open_readonly(Path(sys.argv[1]))) as db:
    require_policy(db)
""", str(field.DB))


def checkout(commit):
    run("git", "checkout", "--no-overwrite-ignore", "--detach", commit)
    field.require(run("git", "rev-parse", "HEAD") == commit, "Unexpected checked-out commit")


def deploy(target):
    field.require(re.fullmatch("[0-9a-f]{40}", target), "Expected a full release SHA")
    field.require(run("git", "rev-parse", "FETCH_HEAD") == target, "Fetched branch does not match the release SHA")
    previous = run("git", "rev-parse", "HEAD")
    log("CURRENT", previous, "TARGET", target)
    field.require(previous in (PREVIOUS_RELEASE, target), "The server checkout differs from the verified prior release")
    field.require(not run("git", "status", "--porcelain", "--untracked-files=no"), "Tracked changes in the OCI checkout")
    field.require(field.DB.is_file(), "Expected the existing OCI database")
    check_services()
    if previous == target:
        check_release_code()
        log("ALREADY_AT_TARGET", target)
        return
    original_branch = run("git", "branch", "--show-current")
    check_database()
    run("sudo", "-n", "true")
    log("PREFLIGHT_OK")
    try:
        run("sudo", "-n", "systemctl", "stop", *API_AND_ANALYSIS, timeout=200)
        field.require(all(active_state(unit) == "inactive" for unit in API_AND_ANALYSIS),
                      "Failed to stop API and analysis")
        require_idle_units()
        check_database()
        make_backup()
        checkout(target)
        check_release_code()
        since = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        run("sudo", "-n", "systemctl", "start", *API_AND_ANALYSIS, timeout=200)
        check_services()
        log("API_OK")
        field.wait_for_evaluation(since)
        check_services()
    except BaseException:
        log("ROLLING_BACK_CODE", previous)
        try:
            run("sudo", "-n", "systemctl", "stop", *API_AND_ANALYSIS, timeout=200)
            if run("git", "rev-parse", "HEAD") != previous:
                if original_branch and run("git", "rev-parse", "refs/heads/" + original_branch) == previous:
                    run("git", "checkout", "--no-overwrite-ignore", original_branch)
                else:
                    checkout(previous)
            field.require(run("git", "rev-parse", "HEAD") == previous, "Cannot verify restored code")
            run("sudo", "-n", "systemctl", "start", *API_AND_ANALYSIS, timeout=200)
            check_services()
            log("ROLLBACK_OK", previous)
        except BaseException:
            log("ROLLBACK_INCOMPLETE")
            raise
        raise
    log("DEPLOY_OK", target, "API=active analysis=active history=inactive map=inactive")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    args = parser.parse_args()
    field.require(Path.cwd() == field.BACKEND and Path.home() == field.ROOT.parent and os.geteuid() != 0,
                  "Run from the OCI backend directory as opc")
    field.require(hashlib.sha256(Path(field.__file__).read_bytes()).hexdigest() in HELPER_HASHES,
                  "Unexpected version of the OCI field-test helper")
    os.umask(0o077)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    with (field.DATA / ".field-deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy(args.target)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log("STOPPED", str(exc))
        sys.exit(1)
