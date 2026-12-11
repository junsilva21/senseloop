"""Standalone analysis tick/request worker; does not call Research or game APIs."""
import argparse
import json
import sqlite3
from pathlib import Path
from time import sleep

from admin_read_model import views_from_inputs, write_sensor_states
from analysis_reason_history import ReasonHistorySnapshotChanged, publish_reason_history
from analysis_reevaluation import (
    AnalysisOwnerUnavailable, DEFAULT_INTERVAL_SECONDS, DEFAULT_RETRY_SECONDS,
    lock_busy, run_analysis_cycle,
)
from history_database import HistoryDatabaseUnavailable


def _publish_states(db, stamp, direct, fields, quality):
    write_sensor_states(db, stamp, views_from_inputs(direct, fields, quality))


def publish_analysis(db, snapshot, *, ble_refresh_ok, ble_refresh_error):
    """Persist reason and operation history before acknowledging the same input."""
    publish_reason_history(db, snapshot, ble_refresh_ok=ble_refresh_ok,
                           ble_refresh_error=ble_refresh_error, publish_states=_publish_states)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--interval-seconds",type=int,default=DEFAULT_INTERVAL_SECONDS)
    parser.add_argument("--poll-seconds",type=float,default=1)
    parser.add_argument("--retry-seconds",type=int,default=DEFAULT_RETRY_SECONDS)
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    if not 1<=args.interval_seconds<=86400 or not 1<=args.retry_seconds<=86400 or not 0.1<=args.poll_seconds<=5:
        parser.error("Invalid analysis interval, polling or retry configuration.")
    while True:
        try:
            result = run_analysis_cycle(args.db, interval_seconds=args.interval_seconds,
                                        retry_seconds=args.retry_seconds, publish=publish_analysis)
        except ReasonHistorySnapshotChanged:
            if args.once:
                parser.exit(2, "Analysis inputs changed; requests retained.\n")
            sleep(args.poll_seconds)
            continue
        except AnalysisOwnerUnavailable:
            if args.once:
                parser.exit(2,"Analysis cycle already running.\n")
            sleep(args.poll_seconds)
            continue
        except sqlite3.Error as exc:
            if lock_busy(exc):
                if args.once:
                    parser.exit(2,"Analysis database busy; requests retained.\n")
                print(json.dumps({"status":"DB_BUSY"}),flush=True)
                sleep(args.poll_seconds)
                continue
            parser.exit(2,"Analysis database failure; requests retained.\n")
        except (HistoryDatabaseUnavailable,ValueError):
            parser.exit(2,"Check existing database and analysis configuration.\n")
        if args.once or result.status!="IDLE":
            print(json.dumps(result.report(),ensure_ascii=False),flush=True)
        if args.once:
            return int(result.status=="DEFERRED")
        sleep(args.poll_seconds)


if __name__=="__main__":
    raise SystemExit(main())
