"""Signed CML account preferences and global plain-text reminder templates."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import AttendanceEmailRevision as Revision
from app.db.models import CmlProfileProvision
from app.services.attendance_mcp_operations import commit_attendance_mutation

ARRIVAL_REMINDER = "missing_arrival"
SAME_DAY_DEPARTURE_REMINDER = "missing_departure_after_shift"
PREVIOUS_DAY_DEPARTURE_REMINDER = "missing_departure_previous_day"
ARRIVAL_SUBJECT = "Nemas zapsany prichod"
DEPARTURE_SUBJECT = "Jsi jeste v praci? Nemas zapsan odchod"

DEFAULTS = {
    ARRIVAL_REMINDER: {
        "subject": ARRIVAL_SUBJECT,
        "body": "Nemas zapsany prichod.\n\nProsim zkontroluj dnesni dochazku.",
    },
    SAME_DAY_DEPARTURE_REMINDER: {
        "subject": DEPARTURE_SUBJECT,
        "body": "Mas naplanovane ukonceni smeny, ale stale nemas zapsan odchod.\n\n"
        "Jsi jeste v praci, nebo jsi jen zapomnel zapsat odchod? Prosim zkontroluj dnesni dochazku.",
    },
    PREVIOUS_DAY_DEPARTURE_REMINDER: {
        "subject": DEPARTURE_SUBJECT,
        "body": "Vcera mas zapsan prichod bez odchodu.\n\n"
        "Nezapomnel(a) jsi dopsat vcerejsi odchod z prace? Prosim zkontroluj dochazku za predchozi den.",
    },
}


def latest(db: Session, key: str) -> dict[str, Any]:
    row = db.scalar(
        select(Revision).where(Revision.key == key).order_by(Revision.revision.desc()).limit(1)
    )
    if row:
        return {**row.value, "revision": row.revision}
    return {**DEFAULTS.get(key, {"mode": "on"}), "revision": 0}


def update(
    db: Session, scope: dict[str, Any], actor: str, raw: bytes
) -> tuple[dict[str, Any], int]:
    templates = scope["area"] == "settings"
    if not raw:
        if templates:
            return {key: latest(db, key) for key in DEFAULTS}, 200
        return latest(db, scope["target"]), 200
    invalid = {"error": "INVALID_PAYLOAD"}, 422
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        return invalid
    if not isinstance(data, dict) or type(data.get("revision")) is not int:
        return invalid
    expected = data.pop("revision")
    if templates:
        key = data.pop("type", None)
        if not isinstance(key, str) or key not in DEFAULTS or set(data) != {"subject", "body"}:
            return invalid
        if any(not isinstance(v, str) or not v.strip() or "\x00" in v for v in data.values()):
            return invalid
        if (
            len(data["subject"]) > 200
            or len(data["subject"].splitlines(keepends=True)) != 1
            or any(x in data["subject"] for x in "\r\n")
            or len(data["body"]) > 10000
        ):
            return invalid
    else:
        key = scope["target"]
        if set(data) != {"mode"} or data["mode"] not in ("on", "off", "required"):
            return invalid
    current = latest(db, key)
    if scope["area"] == "self" and (current["mode"] == "required" or data["mode"] == "required"):
        return {"error": "ATTENDANCE_EMAIL_REQUIRED"}, 403
    if expected != current["revision"]:
        return {"error": "VERSION_CONFLICT"}, 409
    db.add(
        Revision(
            key=key, revision=expected + 1, native_id=scope.get("nativeId"), value=data, actor=actor
        )
    )
    try:
        commit_attendance_mutation(db, counts={"revision": expected + 1})
    except IntegrityError:
        db.rollback()
        return {"error": "VERSION_CONFLICT"}, 409
    return {**data, "revision": expected + 1}, 200


def message_for(
    db: Session, native_id: int, kind: str, scheduled: datetime
) -> tuple[str, str] | None:
    # Imported profiles have an explicit signed link. Later provisioning also resolves
    # a preference saved before the account had an attendance profile.
    provision = select(CmlProfileProvision.central_user_id).where(
        CmlProfileProvision.native_id == native_id
    )
    rows = db.execute(
        select(Revision.value, Revision.created_at)
        .where(or_(Revision.native_id == native_id, Revision.key.in_(provision)))
        .order_by(Revision.revision.desc())
    )
    for value, changed in rows:
        if value["mode"] == "off":
            return None
        if (changed if changed.tzinfo else changed.replace(tzinfo=UTC)) <= scheduled:
            break
    template = latest(db, kind)
    return template["subject"], template["body"]
