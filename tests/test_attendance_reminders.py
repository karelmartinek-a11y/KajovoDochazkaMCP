from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.models import (
    AttendanceEvent,
    AttendanceReminderEvent,
    Base,
    Employment,
    EmploymentType,
    PortalUser,
    PortalUserRole,
    ShiftPlan,
)
from app.services.attendance_reminders import (
    PREVIOUS_DAY_DEPARTURE_REMINDER,
    SAME_DAY_DEPARTURE_REMINDER,
    process_attendance_reminders,
)
from app.services.prague_time import PRAGUE_TIMEZONE


def _db_with_employment() -> tuple[Session, Employment]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine)
    user = PortalUser(email="reminder@example.test", name="Reminder", role=PortalUserRole.EMPLOYEE)
    employment = Employment(
        user=user,
        title="Test",
        employment_type=EmploymentType.DPP_DPC,
        start_date=date(2026, 1, 1),
    )
    db.add(employment)
    db.commit()
    db.refresh(employment)
    return db, employment


def test_reminder_uses_odd_same_day_time_count() -> None:
    db, employment = _db_with_employment()
    db.add_all(
        [
            ShiftPlan(
                employment_id=employment.id,
                date=date(2026, 8, 10),
                arrival_time="08:00",
                departure_time="18:00",
            ),
            AttendanceEvent(
                employment_id=employment.id,
                occurred_at=datetime(2026, 8, 10, 6, tzinfo=PRAGUE_TIMEZONE),
            ),
        ]
    )
    db.commit()
    sent: list[str] = []

    process_attendance_reminders(
        db,
        object(),  # type: ignore[arg-type]
        now=datetime(2026, 8, 10, 20, 30, tzinfo=PRAGUE_TIMEZONE),
        send_email=lambda _email, subject, _body: sent.append(subject),
    )

    assert sent
    reminder_types = db.execute(select(AttendanceReminderEvent.reminder_type)).scalars().all()
    assert reminder_types
    assert set(reminder_types) == {SAME_DAY_DEPARTURE_REMINDER}


def test_reminder_keeps_each_calendar_day_independent() -> None:
    db, employment = _db_with_employment()
    db.add_all(
        [
            AttendanceEvent(
                employment_id=employment.id,
                occurred_at=datetime(2026, 8, 9, 6, tzinfo=PRAGUE_TIMEZONE),
            ),
            AttendanceEvent(
                employment_id=employment.id,
                occurred_at=datetime(2026, 8, 10, 7, tzinfo=PRAGUE_TIMEZONE),
            ),
        ]
    )
    db.commit()

    process_attendance_reminders(
        db,
        object(),  # type: ignore[arg-type]
        now=datetime(2026, 8, 10, 8, 30, tzinfo=PRAGUE_TIMEZONE),
        send_email=lambda _email, _subject, _body: None,
    )

    reminder_types = db.execute(select(AttendanceReminderEvent.reminder_type)).scalars().all()
    assert PREVIOUS_DAY_DEPARTURE_REMINDER in reminder_types


def test_email_preference_and_templates_preserve_slots() -> None:
    from app.db.models import AttendanceEmailRevision as Revision
    from app.services.attendance_email import ARRIVAL_REMINDER

    db, job = _db_with_employment()
    day = date(2026, 8, 10)
    db.add(ShiftPlan(employment_id=job.id, date=day, arrival_time="08:00", departure_time="18:00"))
    db.commit()
    sent = []

    def at(minute):
        return datetime(2026, 8, 10, 8, minute, tzinfo=PRAGUE_TIMEZONE)

    def run(minute):
        return process_attendance_reminders(
            db, object(), now=at(minute),  # type: ignore[arg-type]
            send_email=lambda _, subject, body: sent.append((subject, body))
        )

    assert run(4) == 0
    assert run(5) == 1
    assert sent[0][0] == "Nemas zapsany prichod"
    for rev, mode, minute in [(1, "off", 6), (2, "required", 26)]:
        db.add(Revision(key="test", revision=rev, value={"mode": mode}, native_id=job.user.id,
                        actor="owner", created_at=at(minute).replace(hour=6, tzinfo=None)))
        db.commit()
        assert run(25 if rev == 1 else 26) == 0
    db.add(Revision(key=ARRIVAL_REMINDER, revision=1, value={"subject": "Směna", "body": "Nový text"},
                    actor="owner"))
    db.commit()
    assert run(35) == 1
    assert sent[-1] == ("Směna", "Nový text")
    assert run(59) == 1
    assert run(59) == 0
    assert list(db.scalars(select(AttendanceReminderEvent.sequence_no).order_by(
        AttendanceReminderEvent.sequence_no))) == [1, 4, 5]


def test_disabled_before_provisioning_applies_to_all_reminder_types() -> None:
    from app.db.models import AttendanceEmailRevision, CmlProfileProvision
    from app.services.attendance_email import DEFAULTS, message_for

    db, job = _db_with_employment()
    db.add(AttendanceEmailRevision(key="unlinked", revision=1, value={"mode": "off"}, actor="self"))
    db.commit()
    slot = datetime(2026, 8, 10, 8, 5, tzinfo=PRAGUE_TIMEZONE)
    for kind, template in DEFAULTS.items():
        assert message_for(db, job.user.id, kind, slot) == (template["subject"], template["body"])
    db.add(CmlProfileProvision(operation_id="operation", central_user_id="unlinked",
                               fingerprint="synthetic", native_id=job.user.id))
    db.commit()
    for kind in DEFAULTS:
        assert message_for(db, job.user.id, kind, slot) is None
