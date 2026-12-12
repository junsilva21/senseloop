"""One-time transition from the OCI field build to separate evaluation.

Run as opc with the deployment Git SHA. The existing API and collection units
keep their user, credentials, executable and arguments. No registry, map worker,
Research write, package installation, or production DB replacement.
"""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

ROOT = Path('/home/opc/senseloop')
DATA = ROOT.parent / 'senseloop-data'
DB = DATA / 'senseloop.sqlite3'
BACKEND = ROOT / 'backend'
PYTHON = BACKEND / '.venv/bin/python'
UNITS = Path('/etc/systemd/system')
API = 'senseloop-backend.service'
HISTORY = 'senseloop-research-worker.service'
ANALYSIS = 'senseloop-analysis-worker.service'
DROPIN = UNITS / (HISTORY + '.d') / '50-senseloop-external-analysis.conf'
BASE = 'a342202e2586f199247ddd890c5cce63f3abb6ff'


def run(*args):
    subprocess.run(args, check=True)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def control(*args):
    run('sudo', '-n', 'systemctl', *args)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def running_config(service):
    pid = int(output('systemctl', 'show', '-p', 'MainPID', '--value', service))
    require(pid > 0, f'{service} is not running')
    proc = Path('/proc') / str(pid)
    env = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(b'\0') if b'=' in item)
    cmd = (proc / 'cmdline').read_bytes().decode().split('\0')
    require((proc / 'cwd').resolve() == BACKEND, f'Unexpected working directory for {service}')
    # Only approved default decision settings are used on this field machine.
    require(not env.get(b'SENSELOOP_ANALYSIS_SETTINGS') and not env.get(b'SENSELOOP_DIRECT_MAX_LAG_SECONDS'),
            'Custom analysis settings detected. Align all workers before rollout.')
    if service == API:
        require(env.get(b'SENSELOOP_DB') == os.fsencode(DB), 'Unexpected API DB')
        require(not env.get(b'SENSELOOP_SENSOR_REGISTRY'), 'Registry changed since preflight')
    else:
        require('--db' in cmd and cmd[cmd.index('--db') + 1] == str(DB), f'Unexpected DB for {service}')
    if service == HISTORY:
        require('direct_sync_worker' in cmd and '--require-existing-db' in cmd, 'Check history arguments')
    return env.get(b'SENSELOOP_EXTERNAL_ANALYSIS') == b'1'


def open_readonly(path):
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)


def check_idle(db):
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds')
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone():
        busy = db.execute("""SELECT 1 FROM attempts WHERE
            (status='GPS_PENDING' AND gps_deadline>=?) OR
            (status IN ('ACTIVE','SUBMISSION_GRACE') AND (
                submission_deadline>=? OR json_extract(snapshot,'$.completionReceipt.receivedAt') IS NOT NULL
            )) OR
            status IN ('COMPLETION_PENDING','REWARD_PENDING') LIMIT 1""", (now, now)).fetchone()
        require(not busy, 'A mission is still in progress. Finish or recover it before deploying.')


def backup_database(path):
    with closing(open_readonly(path)) as source:
        check_idle(source)
        size = source.execute('PRAGMA page_count').fetchone()[0] * source.execute('PRAGMA page_size').fetchone()[0]
        require(shutil.disk_usage(path.parent).free > size * 2 + 128 * 1024**2, 'Insufficient backup space')
        fd, name = tempfile.mkstemp(dir=path.parent, prefix='before-field-', suffix='.sqlite3')
        os.close(fd)
        try:
            with closing(sqlite3.connect(name)) as dest:
                source.backup(dest, pages=512)
                require(dest.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'Backup integrity check failed')
        except Exception:
            Path(name).unlink(missing_ok=True)
            raise
        print('BACKUP_OK', name, flush=True)


def ready():
    local = build_opener(ProxyHandler({}))
    for _ in range(30):
        try:
            with local.open('http://127.0.0.1:8000/health', timeout=2) as reply:
                if reply.status == 200 and reply.read().strip() == b'{"status":"ok"}':
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError('Local health check failed')


def wait_for_evaluation(since):
    for _ in range(90):
        with closing(open_readonly(DB)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='analysis_recheck_progress'").fetchone():
                row = db.execute("""SELECT count(*),max(ble_checkpoint_error) FROM analysis_recheck_progress
                                    WHERE evaluated_at>=?""", (since,)).fetchone()
                if row[0] == 34:
                    require(row[1] is None, f'BLE checkpoint error: {row[1]}')
                    print('ANALYSIS_OK 34/34', flush=True)
                    return
        time.sleep(1)
    raise RuntimeError('No new full evaluation within 90 seconds')


def start_history(stopped_at):
    # The persistent Retry-After boundary remains in SQLite across restarts.
    time.sleep(max(0, 62 - (time.monotonic() - stopped_at)))
    control('start', HISTORY)


def deploy(target):
    os.chdir(ROOT)
    require(re.fullmatch('[0-9a-f]{40}', target), 'Expected a full commit SHA')
    run('git', 'merge-base', '--is-ancestor', BASE, target)
    old = output('git', 'rev-parse', 'HEAD')
    require(not output('git', 'status', '--porcelain'), 'Uncommitted files found')
    if old == target:
        verify()
        return
    require(old == BASE and not output('git', 'branch', '--show-current'), 'Unexpected current checkout')
    require(not os.path.lexists(DROPIN) and not os.path.lexists(UNITS / ANALYSIS), 'Existing analysis configuration found')
    loaded = subprocess.run(['systemctl', 'show', '-p', 'LoadState', '--value', ANALYSIS],
                            stdout=subprocess.PIPE, text=True)
    require(loaded.stdout.strip() == 'not-found',
            'Another analysis service exists')
    run('sudo', '-n', 'true')
    running_config(API)
    require(not running_config(HISTORY), 'Analysis already delegated')
    ready()
    backup_database(DB)
    switched = installed = enabled = False
    control('stop', HISTORY)
    stopped = time.monotonic()
    try:
        control('stop', API)
        with closing(open_readonly(DB)) as db:
            check_idle(db)
        run('git', 'switch', '--detach', target)
        switched = True
        os.chdir(BACKEND)
        run(PYTHON, '-c', 'import main, analysis_recheck_worker, direct_sync_worker')
        subprocess.run([PYTHON, '-m', 'analysis_policy', '--check-db', DB], check=True, stdout=subprocess.DEVNULL)
        unit = BACKEND / 'deploy' / ANALYSIS
        run('sudo', '-n', 'systemd-analyze', 'verify', unit)
        installed = True
        with tempfile.NamedTemporaryFile(mode='w') as conf:
            conf.write('[Service]\nEnvironment=SENSELOOP_EXTERNAL_ANALYSIS=1\n')
            conf.flush()
            run('sudo', '-n', 'install', '-D', '-m', '0644', conf.name, DROPIN)
        run('sudo', '-n', 'install', '-m', '0644', unit, UNITS / ANALYSIS)
        control('daemon-reload')
        control('start', API)
        ready()
        running_config(API)
        since = datetime.now(timezone.utc).isoformat(timespec='microseconds')
        enabled = True
        control('enable', '--now', ANALYSIS)
        wait_for_evaluation(since)
        print('API_OK. Restarting the original history collector after its quiet period.', flush=True)
        start_history(stopped)
        time.sleep(3)
        verify()
    except BaseException:
        print('Deployment failed. Returning to the previous services without replacing the database.', flush=True)
        os.chdir(ROOT)
        if enabled:
            control('disable', '--now', ANALYSIS)
        if installed:
            if output('systemctl', 'show', '-p', 'ActiveState', '--value', HISTORY) != 'inactive':
                stopped = time.monotonic()
            control('stop', HISTORY)
            run('sudo', '-n', 'rm', '-f', DROPIN, UNITS / ANALYSIS)
            control('daemon-reload')
        if switched:
            control('stop', API)
            run('git', 'switch', '--detach', old)
        control('start', API)
        start_history(stopped)
        raise


def verify():
    ready()
    for service in (API, HISTORY, ANALYSIS):
        run('systemctl', 'is-active', '--quiet', service)
        delegated = running_config(service)
        if service == HISTORY:
            require(delegated, 'History worker did not delegate analysis')
    print('FIELD_OK', output('git', 'rev-parse', '--short', 'HEAD'), 'API + history + analysis', flush=True)


if __name__ == '__main__':
    require(os.geteuid() != 0 and Path.home() == ROOT.parent, 'Run as opc')
    with (DATA / '.field-deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy(sys.argv[1])
