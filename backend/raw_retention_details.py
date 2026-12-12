"""Opt-in, read-only Direct/Mobile retention and #30 replay-source detail.

No repair simulation, TEMP tables, deletion, API calls or DB writes.
A REVIEW_CANDIDATE remains review-only, including when no pending legacy
timestamp issue was detected. The report never constitutes a deletion plan.
"""
import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from raw_retention_audit import (
    DEFAULT_DAYS, HISTORY_WINDOWS, KST, UTC, REVIEW, aware, has_columns,
    history_reason, iter_history_window_stats, stamp, window_identity,
)
from history_page_payload import page_members
from repair_history_timestamps import LEGACY_VERSION

# Policy externalization is a separate PR; honor its binding when installed.
try:
    from analysis_policy import AnalysisPolicyMismatch, require_policy
except ModuleNotFoundError as exc:
    if exc.name != "analysis_policy":
        raise
    class AnalysisPolicyMismatch(RuntimeError):
        pass

    def require_policy(db):
        return None

from sensor_analysis.history import canonical_sensor, history_row_fingerprint

RAW_COLUMNS = ("window_key","page_number","rows_json","next_cursor")
META_COLUMNS = ("window_key","sensor","end_at","checked_at")
ASSESSMENT_COLUMNS = ("fingerprint","sensor","mode","rule_version","measured_at","input_errors")
# Exactly the #30 pending predicate for readable stored error arrays; malformed
# metadata is separately reported, never interpreted as an absence of work.
LEGACY_WHERE = """rule_version=? AND measured_at IS NULL AND
    EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(input_errors)
        THEN input_errors ELSE '[]' END) WHERE value='INVALID_TIMESTAMP')"""


def _path(sensor,mode):
    if isinstance(sensor,str) and canonical_sensor(sensor)==sensor and mode in HISTORY_WINDOWS:
        return sensor,mode
    return None,None


def _pending_paths(db):
    if not has_columns(db,"direct_history_assessments",ASSESSMENT_COLUMNS):
        return {"status":"NOT_AVAILABLE","total":None,"unassigned":None,"malformed":None}, {}
    by_path=Counter()
    unassigned=0
    for sensor,mode,count in db.execute(f"""SELECT sensor,mode,COUNT(*)
        FROM direct_history_assessments WHERE {LEGACY_WHERE} GROUP BY sensor,mode""",
        (LEGACY_VERSION,)):
        key=_path(sensor,mode)
        if key==(None,None):
            unassigned+=count
        else:
            by_path[key]+=count
    malformed=db.execute("""SELECT COUNT(*) FROM direct_history_assessments
        WHERE rule_version=? AND measured_at IS NULL AND
        (input_errors IS NULL OR NOT json_valid(input_errors) OR
         CASE WHEN json_valid(input_errors) THEN json_type(input_errors)!='array' ELSE 0 END)""",
        (LEGACY_VERSION,)).fetchone()[0]
    return {"status":"PARTIAL" if malformed or unassigned else "AVAILABLE",
            "total":sum(by_path.values())+unassigned,"unassigned":unassigned,
            "malformed":malformed},by_path


def _raw_legacy_matches(db,key,*,pending_status,has_pages):
    """Find true page membership, not just an assessment's first window_key.

    A raw fingerprint may occur in another window (even another requested
    path). Count unique pending refs within this window only; do not leak the
    fingerprints, payload, or cursor.
    """
    if pending_status=="NOT_AVAILABLE":
        return {"status":"NOT_AVAILABLE","unique_matches":None,"assessment_paths":[]}
    if not has_pages:
        return {"status":"RAW_NOT_AVAILABLE","unique_matches":None,"assessment_paths":[]}
    matches={}
    partial=False
    for (encoded,) in db.execute("SELECT rows_json FROM history_sync_pages WHERE window_key=? ORDER BY page_number",(key,)):
        try:
            rows = json.loads(encoded)
            if not isinstance(rows, list):
                page_members(encoded)  # An already compacted page has no repairable raw members.
                continue
            refs = set()
            for row in rows:
                if not isinstance(row, dict):
                    partial = True
                    continue
                try:
                    refs.add(history_row_fingerprint(row))
                except (ValueError, TypeError, RecursionError):
                    partial = True
            refs = list(refs)
        except (ValueError,TypeError,RecursionError):
            partial=True
            continue
        for pos in range(0,len(refs),400):
            chunk=refs[pos:pos+400]
            marks=",".join("?" for _ in chunk)
            for ref,sensor,mode in db.execute(f"""SELECT fingerprint,sensor,mode
                FROM direct_history_assessments WHERE fingerprint IN ({marks}) AND {LEGACY_WHERE}""",
                (*chunk,LEGACY_VERSION)):
                matches[ref]=_path(sensor,mode)
    counts=Counter(matches.values())
    paths=[{"sensor_id":sensor,"mode":mode,"unique_matches":count}
           for (sensor,mode),count in sorted(counts.items(),key=lambda item:(item[0][0] or "",item[0][1] or ""))]
    return {"status":"PARTIAL" if partial else "CHECKED","unique_matches":len(matches),
            "assessment_paths":paths}


def _metadata(db,key,identity):
    if identity is None:
        return None
    mode,sensor,_,end=identity
    table=HISTORY_WINDOWS[mode]
    if not has_columns(db,table,META_COLUMNS):
        return None
    row=db.execute(f"SELECT sensor,end_at,checked_at FROM {table} WHERE window_key=?",(key,)).fetchone()
    if row is None or row[0]!=sensor or aware(row[1])!=end:
        return None
    return row


def _windows(db,raw_available):
    """Yield raw-backed windows first, then registered metadata-only windows.

    The second group matters: the aggregate audit inventories stored raw pages,
    so a completed window with *zero* pages cannot appear in its counts.
    """
    if raw_available:
        for key,pages,bytes_,raw_count,unreadable,minimum,maximum,finals,final_page in iter_history_window_stats(db):
            identity=window_identity(key)
            count={"windows":1,"pages":pages,"known_raw_rows":raw_count,
                   "unreadable_pages":unreadable,"payload_bytes":bytes_}
            yield key,identity,count,(minimum,maximum,finals,final_page),_metadata(db,key,identity),None
    for mode,table in HISTORY_WINDOWS.items():
        if not has_columns(db,table,META_COLUMNS):
            continue
        absent=(" WHERE NOT EXISTS (SELECT 1 FROM history_sync_pages p WHERE p.window_key=w.window_key)"
                if raw_available else "")
        for key,sensor,end_at,checked_at in db.execute(f"""SELECT window_key,sensor,end_at,checked_at
            FROM {table} w{absent} ORDER BY window_key"""):
            identity=window_identity(key)
            if identity is not None and (identity[0]!=mode or identity[1]!=sensor or identity[3]!=aware(end_at)):
                identity=None
            count={"windows":1,"pages":0,"known_raw_rows":0,
                   "unreadable_pages":0,"payload_bytes":0} if raw_available else {
                   "windows":1,"pages":None,"known_raw_rows":None,
                   "unreadable_pages":None,"payload_bytes":None}
            yield key,identity,count,None,(sensor,end_at,checked_at),mode


def _describe(db,record,*,pending,by_path,cutoff,protected_before,as_of,raw_available):
    key,identity,count,chain,metadata,metadata_mode=record
    if identity is not None:
        mode,sensor,start,end=identity
    else:
        mode=(metadata_mode or "unknown")
        sensor=metadata[0] if metadata and _path(metadata[0],mode)!=(None,None) else None
        start=None
        end=aware(metadata[1]) if metadata else None
    checked=aware(metadata[2]) if metadata is not None else None
    has_pages=chain is not None
    age=("UNCONFIRMED" if end is None else
         "OLDER_THAN_CUTOFF" if end<cutoff else "AT_OR_AFTER_CUTOFF")
    if has_pages:
        reason=history_reason(db,key,identity,count,chain,cutoff,protected_before,as_of)
        raw_status=("RAW_RETAINED_AS_REFERENCES" if reason=="RAW_RETAINED_AS_REFERENCES" else "STORED_PAGES")
    else:
        reason=None  # not counted in the approved raw-backed summary
        raw_status=("RAW_SCHEMA_UNAVAILABLE" if not raw_available else
                    "COMPLETED_WINDOW_RAW_MISSING" if checked is not None else "WINDOW_RAW_NOT_PRESENT")
    path=(sensor,mode)
    pending_count=by_path.get(path,0) if pending["status"]!="NOT_AVAILABLE" and _path(*path)!=(None,None) else None
    matches=_raw_legacy_matches(db,key,pending_status=pending["status"],has_pages=has_pages)
    preserve=[]
    if identity is None or metadata is None:
        preserve.append("WINDOW_IDENTITY_UNCONFIRMED")
    if reason is not None and reason!=REVIEW:
        preserve.append(reason)
    if not has_pages:
        preserve.append(raw_status)
    if identity is not None and metadata is not None:
        # #30 rebuild_path covers *all* registered windows of the affected
        # sensor/path. Even normally assessed or empty completed pages are
        # replay dependencies; future rerules may require these too.
        preserve.extend(("FUTURE_TIMESTAMP_OR_QUALITY_REPLAY_SOURCE",
                         "WINDOW_COVERAGE_AND_CURSOR_SOURCE"))
    if pending_count:
        preserve.append("PENDING_LEGACY_TIMESTAMP_REPAIR_PATH")
    if matches["unique_matches"]:
        preserve.append("PENDING_LEGACY_TIMESTAMP_RAW_REFERENCE")
    if pending["status"]!="AVAILABLE":
        preserve.append("REPAIR_BACKLOG_NOT_FULLY_CONFIRMED")
    if matches["status"]!="CHECKED":
        preserve.append("RAW_REFERENCE_CHECK_INCOMPLETE")
    if reason==REVIEW:
        preserve.append("REVIEW_ONLY_NO_DELETION_CONTRACT")
    return {"sensor_id":sensor,"mode":mode,"start_at":stamp(start) if start else None,
            "end_at":stamp(end) if end else None,"checked_at":stamp(checked) if checked else None,
            "identity_status": ("CONFIRMED" if identity is not None and metadata is not None
                                else "KEY_ONLY" if identity is not None else "UNCONFIRMED"),
            "age_by_window_end":age,"aggregate_reason":reason,"counted_in_aggregate":has_pages,
            "raw_status":raw_status,**count,"preservation_reasons":preserve,
            "pending_legacy_assessments_on_path":pending_count,
            "pending_legacy_raw_refs_in_window":matches,
            "deletion_allowed":False}


def audit_retention_details(db,*,as_of,days=DEFAULT_DAYS,sensor=None,mode=None,
                            older_only=False,limit=200,offset=0):
    """Single read snapshot. Bounded output, global backlog metadata.

    Pagination is deterministic on an unchanged backup. The data is not a
    consistent cross-request snapshot on a changing live database.
    """
    if (as_of.utcoffset() is None or type(days) is not int or not 1<=days<=365
            or type(limit) is not int or not 1<=limit<=1000
            or type(offset) is not int or offset<0
            or (sensor is not None and (not isinstance(sensor,str) or canonical_sensor(sensor)!=sensor))
            or mode not in (None,"direct","mobile","unknown")):
        raise ValueError("Invalid detail inspection parameters.")
    as_of=as_of.astimezone(UTC)
    cutoff=as_of-timedelta(days=days)
    previous_day=as_of.astimezone(KST).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=1)
    protected_before=min(previous_day.astimezone(UTC),as_of-timedelta(hours=24))
    owns=not db.in_transaction
    if owns:
        db.execute("BEGIN")
    try:
        db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        require_policy(db)
        raw_available=has_columns(db,"history_sync_pages",RAW_COLUMNS)
        metadata_available=any(has_columns(db,table,META_COLUMNS) for table in HISTORY_WINDOWS.values())
        pending,by_path=_pending_paths(db)
        rows=[]
        total=0
        for record in _windows(db,raw_available):
            _,identity,_,_,meta,meta_mode=record
            if identity:
                path,owner,_,end=identity
            else:
                path=meta_mode or "unknown"
                owner=meta[0] if meta and _path(meta[0],path)!=(None,None) else None
                end=aware(meta[1]) if meta else None
            if ((sensor is not None and owner!=sensor) or (mode is not None and path!=mode)
                    or (older_only and (end is None or end>=cutoff))):
                continue
            total+=1
            if offset<total<=offset+limit:
                rows.append(_describe(db,record,pending=pending,by_path=by_path,cutoff=cutoff,
                                      protected_before=protected_before,as_of=as_of,raw_available=raw_available))
        return {"version":1,"dry_run":True,"deletion_allowed":False,
                "evaluated_at":stamp(as_of),"retention_days":days,"cutoff_at":stamp(cutoff),
                "status":"AVAILABLE" if raw_available else "PARTIAL" if metadata_available else "NOT_AVAILABLE",
                "legacy_timestamp_backlog":{"legacy_rule_version":LEGACY_VERSION,**pending,
                    "paths":[{"sensor_id":s,"mode":m,"pending_assessments":n}
                             for (s,m),n in sorted(by_path.items())]},
                "filters":{"sensor_id":sensor,"mode":mode,"older_only":older_only},
                "total_matching_windows":total,"offset":offset,"limit":limit,
                "next_offset":offset+limit if offset+limit<total else None,"windows":rows}
    finally:
        if owns:
            db.rollback()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--days",type=int,default=DEFAULT_DAYS)
    parser.add_argument("--sensor")
    parser.add_argument("--mode",choices=("direct","mobile","unknown"))
    parser.add_argument("--older-only",action="store_true")
    parser.add_argument("--limit",type=int,default=200)
    parser.add_argument("--offset",type=int,default=0)
    args=parser.parse_args()
    try:
        with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            report=audit_retention_details(db,as_of=datetime.now(UTC),days=args.days,
                sensor=args.sensor,mode=args.mode,older_only=args.older_only,limit=args.limit,offset=args.offset)
    except AnalysisPolicyMismatch:
        parser.exit(2, "Analysis policy mismatch; inspect the database binding before continuing.\n")
    except (sqlite3.Error,OSError,ValueError):
        parser.exit(2,"Cannot inspect existing SQLite database or invalid inspection options.\n")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
