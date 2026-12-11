"""Preflight, offline evaluation, and service rollback on disposable field databases."""
import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch, call

from deploy import oci_field_test as rollout
import main
from analysis_reevaluation import run_analysis_cycle
from analysis_recheck_worker import publish_analysis


class FieldDeploymentTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "shared.sqlite3"
        self.enterContext(patch.dict(os.environ, {"SENSELOOP_DB": str(self.path)}))
        self.enterContext(patch.object(rollout, 'DB', self.path))
        self.enterContext(redirect_stdout(io.StringIO()))
        with closing(main.open_database()) as db, db:
            main.prepare_attempts(db)
            db.execute("INSERT INTO accounts VALUES ('fixture','test','test','2026-12-10')")

    def test_busy_session_prevents_switch_and_backup(self):
        with closing(main.open_database()) as db, db:
            db.execute("""INSERT INTO attempts(session_id,user_id,sensor_id,request_id,core_version,
                        status,started_at,gps_deadline,snapshot)
                        VALUES ('a','fixture','sensor 07','r','v','GPS_PENDING','2026','2099','{}')""")
        with self.assertRaisesRegex(RuntimeError, 'mission'):
            rollout.backup_database(self.path)
        self.assertFalse(list(self.folder.glob("before-field-*")))

    def test_backup_is_private_and_new_full_cycle_is_required(self):
        rollout.backup_database(self.path)
        backup, = self.folder.glob('before-field-*')
        self.assertEqual(0, backup.stat().st_mode & 0o077)
        since = datetime.now(timezone.utc).isoformat(timespec='microseconds')
        run_analysis_cycle(self.path, publish=publish_analysis)
        rollout.wait_for_evaluation(since)
        with closing(rollout.open_readonly(backup)) as db:
            self.assertEqual(('fixture',), db.execute('SELECT user_id FROM accounts').fetchone())
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='analysis_recheck_progress'").fetchone())
        with patch.object(rollout.time, 'sleep'), self.assertRaisesRegex(RuntimeError, 'full evaluation'):
            rollout.wait_for_evaluation('2099')

    def test_rollback_after_failed_analysis_never_replaces_the_db(self):
        target = 'f' * 40
        with (patch.object(rollout.os, 'chdir'),
              patch.object(rollout, 'DROPIN', self.folder / 'new.conf'),
              patch.object(rollout, 'UNITS', self.folder),
              patch.object(rollout, 'output', side_effect=[rollout.BASE, '', '', 'inactive']),
              patch.object(rollout, 'run') as execute,
              patch.object(rollout, 'control') as control,
              patch.object(rollout, 'running_config', return_value=False),
              patch.object(rollout, 'ready'),
              patch.object(rollout.subprocess, 'run') as command,
              patch.object(rollout.time, 'sleep'),
              patch.object(rollout, 'wait_for_evaluation', side_effect=RuntimeError('publish failed'))):
            command.return_value.stdout = 'not-found'
            inode = self.path.stat().st_ino
            with self.assertRaisesRegex(RuntimeError, 'publish failed'):
                rollout.deploy(target)
            self.assertEqual(inode, self.path.stat().st_ino)
            for rev in (target, rollout.BASE):
                execute.assert_any_call('git', 'switch', '--detach', rev)
            control.assert_any_call('disable', '--now', rollout.ANALYSIS)
            self.assertEqual([call('start', rollout.API), call('start', rollout.HISTORY)],
                             control.call_args_list[-2:])
