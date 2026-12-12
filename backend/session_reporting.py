"""Persist device termination evidence and per-measurement Research status."""

import json
from datetime import timezone
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator


GHOST_SCAN_REQUIRED_MS = 70_000


class ResearchUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clientUploadId: str = Field(min_length=1)
    measurementId: str = Field(min_length=1)
    measuredAt: AwareDatetime
    statusRevision: int = Field(ge=0, strict=True)
    status: Literal["NOT_ATTEMPTED", "PENDING", "SUCCEEDED", "FAILED", "UNKNOWN"]
    reportedAt: AwareDatetime
    recordId: str | None = Field(min_length=1)

    @model_validator(mode="after")
    def validate_evidence(self):
        if (self.status == "SUCCEEDED") != (self.recordId is not None):
            raise ValueError("Only confirmed saves have an external record ID.")
        if self.reportedAt < self.measuredAt:
            raise ValueError("The report cannot predate the measurement.")
        return self

    def normalized(self):
        return self.model_copy(update={
            "measuredAt": self.measuredAt.astimezone(timezone.utc),
            "reportedAt": self.reportedAt.astimezone(timezone.utc),
        }).model_dump(mode="json")


class ResearchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reportId: UUID
    researchUpload: ResearchUpload


def prepare_reporting(db):
    db.execute("""CREATE TABLE IF NOT EXISTS attempt_terminations (
        user_id TEXT NOT NULL, request_id TEXT NOT NULL, session_id TEXT NOT NULL,
        payload TEXT NOT NULL, response TEXT, error_status INTEGER, error_code TEXT,
        PRIMARY KEY (user_id, request_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS research_uploads (
        session_id TEXT NOT NULL, upload_id TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (session_id, upload_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS research_upload_reports (
        session_id TEXT NOT NULL, report_id TEXT NOT NULL, payload TEXT NOT NULL,
        response TEXT, error_code TEXT, PRIMARY KEY (session_id, report_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS research_upload_conflicts (
        id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, upload_id TEXT,
        source TEXT NOT NULL, reason TEXT NOT NULL, recorded_at TEXT NOT NULL
    )""")


def read_uploads(db, session_id):
    return [
        json.loads(row[0]) for row in db.execute(
            """SELECT payload FROM research_uploads WHERE session_id=?
            ORDER BY json_extract(payload, '$.measuredAt'), upload_id""", (session_id,)
        )
    ]


def permits_transition(prior, incoming):
    after = incoming["status"]
    before = prior["status"]
    if before == "PENDING":
        return after != "NOT_ATTEMPTED"
    if before == "NOT_ATTEMPTED":
        # A report can skip the PENDING revision if it was lost in transit.
        return after == "PENDING" or (
            after != "NOT_ATTEMPTED" and incoming["statusRevision"] - prior["statusRevision"] > 1
        )
    return before == "UNKNOWN" and after == "SUCCEEDED" and bool(incoming["recordId"])


def update_upload(db, session_id, incoming):
    key = (session_id, incoming["clientUploadId"])
    row = db.execute(
        "SELECT payload FROM research_uploads WHERE session_id=? AND upload_id=?", key
    ).fetchone()
    if row is not None:
        prior = json.loads(row[0])
        if any(prior[field] != incoming[field] for field in ("measurementId", "measuredAt")):
            return None, "IDENTITY_MISMATCH"
        revision = incoming["statusRevision"] - prior["statusRevision"]
        if revision <= 0:
            if revision == 0 and incoming != prior:
                return None, "REVISION_CONFLICT"
            return prior, None
        if not permits_transition(prior, incoming):
            return None, "INVALID_TRANSITION"
    db.execute("""INSERT INTO research_uploads (session_id, upload_id, payload) VALUES (?, ?, ?)
        ON CONFLICT(session_id, upload_id) DO UPDATE SET payload=excluded.payload""",
        (*key, json.dumps(incoming)))
    return incoming, None


def audit_conflict(db, session_id, upload_id, source, issue, stamp):
    db.execute("""INSERT INTO research_upload_conflicts
        (session_id, upload_id, source, reason, recorded_at) VALUES (?, ?, ?, ?, ?)""",
        (session_id, upload_id, source, issue, stamp))


def merge_frozen_uploads(db, session_id, snapshots, stamp):
    included = set()
    for raw in snapshots:
        try:
            upload = ResearchUpload.model_validate(raw).normalized()
        except ValidationError:
            audit_conflict(db, session_id, None, "COMPLETION", "INVALID_UPLOAD", stamp)
            continue
        upload_id = upload["clientUploadId"]
        if upload_id in included:
            audit_conflict(db, session_id, upload_id, "COMPLETION", "DUPLICATE_UPLOAD", stamp)
            continue
        included.add(upload_id)
        _, issue = update_upload(db, session_id, upload)
        if issue:
            audit_conflict(db, session_id, upload["clientUploadId"], "COMPLETION", issue, stamp)


def record_report(db, session_id, report, stamp):
    key = (session_id, str(report.reportId))
    incoming = report.researchUpload.normalized()
    payload = json.dumps(report.model_dump(mode="json")["researchUpload"], sort_keys=True)
    prior = db.execute("""SELECT payload, response, error_code FROM research_upload_reports
        WHERE session_id=? AND report_id=?""", key).fetchone()
    if prior is not None:
        if prior["payload"] != payload:
            return None, "IDEMPOTENCY_CONFLICT"
        return json.loads(prior["response"]), prior["error_code"]

    current, issue = update_upload(db, session_id, incoming)
    error_code = None
    if issue:
        audit_conflict(db, session_id, incoming["clientUploadId"], "REPORT", issue, stamp)
        error_code = "IDEMPOTENCY_CONFLICT"
    db.execute("""INSERT INTO research_upload_reports
        (session_id, report_id, payload, response, error_code) VALUES (?, ?, ?, ?, ?)""",
        (*key, payload, json.dumps(current), error_code))
    return current, error_code
