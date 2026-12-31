"""Monthly attendance query cost, export completeness and print limits."""

import csv
import io
import zipfile
from datetime import date, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import event

from app.api.v1.admin_attendance import list_month_sheets
from app.api.v1.admin_export import build_csv_or_zip
from app.db.models import AttendanceEvent, Employment, EmploymentType, ShiftPlan
from app.services import attendance_pdf
from app.services.attendance_mcp_reads import print_preview
from app.services.czech_holidays import FIXED_HOLIDAY_LABELS
from app.services.prague_time import PRAGUE_TIMEZONE
from app.services.print_locales import WORDS
from tests.test_portal_cookie_auth import _client


@pytest.fixture
def employment():
    client, db, user = _client()
    try:
        yield db, user.employments[0]
    finally:
        client.close()
        db.close()


def add_event(db, key, day, hour):
    db.add(
        AttendanceEvent(
            employment_id=key, occurred_at=datetime(2026, 10, day, hour, tzinfo=PRAGUE_TIMEZONE)
        )
    )


def test_select_budget_independent_of_sheet_count(employment):
    db, emp = employment

    def load(count):
        db.commit()
        statements = []

        def capture(conn, cursor, statement, params, context, many):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(db.get_bind(), "before_cursor_execute", capture)
        try:
            sheets = list_month_sheets(2026, 10, db=db).data
            assert len(sheets) == count
            assert all(len(item.days) == 31 for item in sheets)
            return len(statements)
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", capture)

    single = load(1)
    for i in range(9):
        db.add(
            Employment(
                user=emp.user,
                title=str(i),
                employment_type=EmploymentType.WORK_CONTRACT,
                workload_fraction=1,
                night_hours_enabled=True,
                start_date=date(2026, 10, 1),
            )
        )
    assert load(10) == single <= 8


def test_csv_archive_keeps_distinct_ended_employments_and_literal_values(employment):
    db, emp = employment
    emp.user.name = " =Test"
    emp.title = "+Reception"
    emp.end_date = date(2026, 10, 12)
    emp.is_active = False
    other = Employment(
        user=emp.user,
        title=emp.title,
        employment_type=emp.employment_type,
        workload_fraction=1,
        night_hours_enabled=True,
        start_date=date(2026, 10, 1),
    )
    db.add(other)
    db.flush()
    add_event(db, emp.id, 12, 8)
    db.commit()
    with zipfile.ZipFile(io.BytesIO(build_csv_or_zip(db, "2026-10", None, True)[2])) as archive:
        assert len(set(archive.namelist())) == 2
        assert archive.testzip() is None
    content = build_csv_or_zip(db, "2026-10", emp.id, False)[2].decode()
    row = list(csv.reader(io.StringIO(content)))[1]
    assert row[:2] == ["' =Test", "'+Reception"]
    for month, status in [
        ("2026-11", 404),
        ("0000-01", 400),
        ("2026-1", 400),
        ("2026-10\r\n", 400),
    ]:
        with pytest.raises(HTTPException) as error:
            build_csv_or_zip(db, month, emp.id, False)
        assert error.value.status_code == status


def test_attendance_pdf_full_month_and_explicit_overflow(employment):
    db, emp = employment
    emp.user.name = "Zaměstnanec pro testování dlouhého jména s diakritikou " * 2
    emp.title = "Recepce a noční provoz hotelového střediska s velmi dlouhým názvem směny " * 2
    for day in range(1, 32):
        for hour in range(7, 15):
            add_event(db, emp.id, day, hour)
    db.flush()
    assert set(FIXED_HOLIDAY_LABELS.values()) <= WORDS.keys()
    for locale in ("cs", "en", "sk", "de"):
        for variant in ("detail", "summary"):
            pdf = attendance_pdf.render_attendance(db, 2026, 10, [emp.id], variant, locale)
            assert pdf.startswith(b"%PDF-1.4") and pdf.count(b"/Type /Page ") == 1
    add_event(db, emp.id, 31, 16)
    db.flush()
    preview = print_preview(db, emp.id, 2026, 10, "detail", 0, 7)
    assert (
        preview.overflow_days == ["2026-10-31"] and preview.csv_tool == "attendance_report_export"
    )
    with pytest.raises(HTTPException) as error:
        attendance_pdf.render_attendance(db, 2026, 10, [emp.id], "detail", "cs")
    assert error.value.status_code == 409
    assert "2026-10-31" in error.value.detail["message"]
    assert attendance_pdf.render_attendance(db, 2026, 10, [emp.id], "summary", "cs").startswith(
        b"%PDF-"
    )
    content = build_csv_or_zip(db, "2026-10", emp.id, False)[2].decode()
    assert list(csv.DictReader(io.StringIO(content)))[-1]["PRŮCHOD 9"] == "16:00"


def test_planned_hours_print_with_no_work_metrics(employment, monkeypatch):
    db, emp = employment
    emp.employment_type = EmploymentType.TASK_SHIFT_BASED
    emp.workload_fraction = None
    emp.total_hours_enabled = emp.automatic_breaks_enabled = emp.afternoon_hours_enabled = False
    emp.night_hours_enabled = emp.weekend_hours_enabled = emp.public_holiday_hours_enabled = False
    emp.afternoon_start_minutes = None
    db.add(
        ShiftPlan(
            employment_id=emp.id,
            date=date(2026, 10, 1),
            arrival_time="07:00",
            departure_time="15:00",
        )
    )
    db.flush()
    labels = []
    original = attendance_pdf._draw_text_box

    def record(draw, box, text, **kwargs):
        labels.append(text)
        original(draw, box, text, **kwargs)

    monkeypatch.setattr(attendance_pdf, "_draw_text_box", record)
    attendance_pdf.render_attendance(db, 2026, 10, [emp.id], "summary", "cs")
    assert "8,0 h" in labels and labels.count("—") >= 5
