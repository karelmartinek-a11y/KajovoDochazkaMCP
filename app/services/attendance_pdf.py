"""One A4 landscape sheet per employment using the same monthly facts as the UI."""

from __future__ import annotations

import io
from datetime import date
from typing import Literal

import cairocffi as cairo
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.api.errors import raise_api_error
from app.api.v1.attendance import AttendanceMonthOut, MetricOut, build_months
from app.db.models import Employment
from app.services.employment_access import employment_overlaps_month
from app.services.prague_time import prague_now
from app.services.print_locales import MONTHS, print_text
from app.services.shift_plan_reports import (
    EMPLOYMENT_LABELS_CS,
    MONTH_LABELS_CS,
    PAGE_HEIGHT,
    PAGE_WIDTH,
    PDF_DPI,
    STATUS_LABELS,
    WEEKDAY_SHORT_CS,
    _draw_text_box,
    _fit_text_box,
    _format_hours,
    _rectangle,
    month_range,
)

METRICS = {
    "total": "Celkem",
    "afternoon": "Odpoledne",
    "night": "Noční práce",
    "weekend": "Práce o víkendu",
    "public_holiday": "Práce ve svátku",
}
ABSENCES = {"holiday": "Dovolená", "sickness": "Nemoc", "paragraph": "Paragraf"}
FOOTER = "Tento přehled pro Vás vytiskla KájovoDagmar - Vaše virtuální asistentka"
INK = "#14334B"
TEAL = "#00665E"
LEFT = 68
WIDTH = 2203
MIN_SIZE = 20  # 7.2 pt at 200 dpi


def _label(
    draw: cairo.Context,
    x: int,
    y: int,
    w: int,
    h: int,
    value: str,
    size: int = 22,
    color: str = INK,
) -> None:
    if not value:
        return
    _, fit = _fit_text_box(draw, value, w, h, size)
    if fit < MIN_SIZE:
        raise ValueError("print_capacity_exceeded")
    _draw_text_box(draw, (x, y, x + w, y + h), value, size=fit, fill=color)


def _row(
    draw: cairo.Context,
    y: int,
    height: int,
    widths: list[int],
    values: list[str],
    background: str,
    *,
    dark: bool = False,
    size: int = 22,
) -> None:
    x = LEFT
    for width, value in zip(widths, values, strict=True):
        _rectangle(draw, (x, y, x + width, y + height), fill=background, outline="#C3D0D9")
        _label(draw, x + 4, y + 7, width - 8, height - 12, value, size, "#FFFFFF" if dark else INK)
        x += width


def _page(
    draw: cairo.Context,
    emp: Employment,
    sheet: AttendanceMonthOut,
    title: str,
    detail: bool,
    locale: str,
    stamp: str,
    page: str,
) -> None:
    def tr(key: str) -> str:
        return print_text(key, locale)

    def hours(metric: MetricOut | None) -> str:
        return _format_hours(metric.hours, locale) if metric is not None else "—"

    def values(metrics: dict[str, MetricOut | None] | None) -> list[str]:
        return [
            hours(metrics.get(key)) if metrics and key in sheet.display_metrics else "—"
            for key in METRICS
        ]

    end = emp.end_date.isoformat() if emp.end_date else tr("na dobu neurčitou")
    _label(draw, LEFT, 44, 810, 64, title, 48, TEAL)
    _label(draw, LEFT, 115, 810, 62, tr(EMPLOYMENT_LABELS_CS[emp.employment_type]), 25)
    _label(draw, LEFT, 163, 810, 42, f"{emp.start_date.isoformat()} – {end}", 22)
    _label(draw, 920, 43, 1345, 76, emp.user.name, 32)
    _label(draw, 920, 128, 1345, 79, emp.title, 26, TEAL)
    planned = f"{tr('Plánované hodiny')}   {_format_hours(sheet.planned_hours, locale)}"
    absence = [
        f"{tr(label)}   {hours(sheet.status_metrics.get(key))}" for key, label in ABSENCES.items()
    ]
    if detail:
        widths = [144, 275, *([117] * 8), 142, 165, 165, 196, 180]
        labels = [tr("Datum"), tr("Stav")] + [f"{tr('PRŮCHOD')}\n{i}" for i in range(1, 9)]
        _row(
            draw,
            220,
            68,
            widths,
            labels + [tr(label) for label in METRICS.values()],
            INK,
            dark=True,
            size=20,
        )
        y = 288
        for item in sheet.days:
            day = date.fromisoformat(item.date)
            label = f"{day.day:02d}.{day.month:02d}. {tr(WEEKDAY_SHORT_CS[day.weekday()])}"
            status = tr(STATUS_LABELS[item.effective_status]) if item.effective_status else ""
            times = [event.occurred_at[11:16] for event in item.events]
            shade = {"holiday": "#FFF0D7", "weekend": "#E5EEF4"}.get(item.calendar_tone, "#FFFFFF")
            _row(
                draw,
                y,
                35,
                widths,
                [label, status, *times, *([""] * (8 - len(times))), *values(item.worked)],
                shade,
                size=21,
            )
            y += 35
        _row(
            draw,
            y,
            43,
            [sum(widths[:10]), *widths[10:]],
            [tr("Měsíční součet (h)"), *values(sheet.worked)],
            TEAL,
            dark=True,
        )
        _label(draw, LEFT, y + 62, WIDTH, 43, "      ·      ".join([planned, *absence]), 24)
        holidays = [
            f"{item.date[-2:]}. {tr(item.public_holiday_label)}"
            for item in sheet.days
            if item.public_holiday_label
        ]
        _label(draw, LEFT, y + 110, WIDTH, 49, "    ·    ".join(holidays), 20)
    else:
        _row(draw, 240, 77, [WIDTH], [tr("Souhrnná docházka")], INK, dark=True, size=34)
        rows = [
            (tr(label), value)
            for label, value in zip(METRICS.values(), values(sheet.worked), strict=True)
        ]
        rows += [
            (tr(label), hours(sheet.status_metrics.get(key))) for key, label in ABSENCES.items()
        ]
        rows.append((tr("Plánované hodiny"), _format_hours(sheet.planned_hours, locale)))
        for i, (name, value) in enumerate(rows):
            _row(
                draw,
                317 + i * 120,
                120,
                [1510, WIDTH - 1510],
                [name, value],
                "#EDF5F6" if i % 2 == 0 else "#FFFFFF",
                size=37,
            )
    _label(draw, LEFT, 1575, 1690, 39, tr(FOOTER), 20)
    _label(draw, 1800, 1575, 465, 39, f"{stamp}     ·     {page}", 21, TEAL)
    draw.show_page()


def render_attendance(
    db: Session,
    year: int,
    month: int,
    employment_ids: list[int],
    variant: Literal["detail", "summary"],
    locale: str,
) -> bytes:
    ids = list(dict.fromkeys(employment_ids))
    start, end = month_range(year, month)
    items = {
        emp.id: emp
        for emp in db.scalars(
            select(Employment).options(joinedload(Employment.user)).where(Employment.id.in_(ids))
        )
        if emp.user is not None
        and emp.user.is_active
        and employment_overlaps_month(emp, start, end)
    }
    if not ids or len(items) != len(ids):
        raise_api_error(404, "employment_not_found", "Vybraný úvazek není v měsíci dostupný.")
    sheets = build_months(db, list(items.values()), year, month)
    month_label = MONTH_LABELS_CS[month] if locale == "cs" else MONTHS[locale][month - 1]
    stamp = prague_now().strftime("%d.%m.%Y %H:%M %Z")
    buffer = io.BytesIO()
    scale = 72 / PDF_DPI
    surface = cairo.PDFSurface(buffer, PAGE_WIDTH * scale, PAGE_HEIGHT * scale)
    try:
        surface.restrict_to_version(cairo.PDF_VERSION_1_4)
        draw = cairo.Context(surface)
        draw.scale(scale, scale)
        draw.select_font_face("DejaVu Sans")
        for index, key in enumerate(ids, 1):
            sheet = sheets[key]
            overflow = (
                [day.date for day in sheet.days if len(day.events) > 8]
                if variant == "detail"
                else []
            )
            try:
                if overflow:
                    raise ValueError("print_capacity_exceeded")
                _page(
                    draw,
                    items[key],
                    sheet,
                    f"{month_label} {year}",
                    variant == "detail",
                    locale,
                    stamp,
                    f"{index} / {len(ids)}",
                )
            except ValueError as exc:
                if str(exc) != "print_capacity_exceeded":
                    raise
                message = print_text("Překročena kapacita tisku", locale)
                raise_api_error(
                    409,
                    "print_capacity_exceeded",
                    f"{message} ({key}) {', '.join(overflow)}. CSV: attendance_report_export",
                )
    finally:
        surface.finish()
    return buffer.getvalue()
