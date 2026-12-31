"""Compatibility facade over the single backend time-metrics engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Attendance,
    AttendanceEvent,
    DailyMetricSource,
    Employment,
    EmploymentDailyTimeMetric,
    ShiftPlan,
)
from app.services.czech_holidays import is_czech_public_holiday
from app.services.prague_time import PRAGUE_TIMEZONE, prague_now
from app.services.time_intervals import (
    pair_events,
    paired_event_ids,
    shift_plan_interval,
    shift_plan_intervals,
)
from app.services.time_metrics import (
    STATUS_METRIC_KEYS,
    DailyMetrics,
    DayStatusMetrics,
    MetricValue,
    calculate_daily_metrics,
    calculate_day_status_metrics,
    empty_daily_metrics,
    metric_value,
)


@dataclass(frozen=True)
class DaySummary:
    date: date
    attendance: Attendance | None
    events: list[AttendanceEvent]
    plan: ShiftPlan | None
    effective_status: str | None
    worked: DailyMetrics | None
    planned: DailyMetrics | None
    worked_state: str
    planned_state: str
    status_metrics: DayStatusMetrics

    @property
    def planned_minutes(self) -> int:
        # Scheduling duration is visible even when the profile hides hourly metrics.
        interval = shift_plan_interval(self.plan) if self.plan is not None else None
        return interval.minutes if interval is not None else 0

    @property
    def planned_hours(self) -> float:
        return metric_value(self.planned_minutes).hours


@dataclass(frozen=True)
class MonthSummary:
    day_summaries: list[DaySummary]
    worked: dict[str, MetricValue | None] | None
    planned: dict[str, MetricValue | None] | None
    status_metrics: dict[str, MetricValue | None]

    @property
    def planned_minutes(self) -> int:
        return sum(day.planned_minutes for day in self.day_summaries)

    @property
    def planned_hours(self) -> float:
        return sum(metric_value(day.planned_minutes).tenths for day in self.day_summaries) / 10


def _month_range(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    return start, date(year + (month == 12), 1 if month == 12 else month + 1, 1)


def _sum(values: list[DailyMetrics], key: str) -> MetricValue | None:
    items = [getattr(value, key) for value in values if getattr(value, key) is not None]
    return (
        MetricValue(sum(item.minutes for item in items), sum(item.tenths for item in items))
        if items
        else None
    )


def _sum_status(values: list[DayStatusMetrics], key: str) -> MetricValue | None:
    items = [getattr(value, key) for value in values if getattr(value, key) is not None]
    return (
        MetricValue(sum(item.minutes for item in items), sum(item.tenths for item in items))
        if items
        else None
    )


def _stored_metrics(
    row: EmploymentDailyTimeMetric | None, employment: Employment
) -> DailyMetrics | None:
    if row is None:
        return empty_daily_metrics(employment)

    def value(minutes: int | None, tenths: int | None) -> MetricValue | None:
        return MetricValue(minutes, tenths) if minutes is not None and tenths is not None else None

    return DailyMetrics(
        total=MetricValue(row.total_minutes, row.total_tenths),
        afternoon=value(row.afternoon_minutes, row.afternoon_tenths),
        night=value(row.night_minutes, row.night_tenths),
        weekend=value(row.weekend_minutes, row.weekend_tenths),
        public_holiday=value(row.public_holiday_minutes, row.public_holiday_tenths),
    )


def build_month_summaries(
    db: Session,
    *,
    employments: list[Employment],
    year: int,
    month: int,
    use_persisted: bool = True,
    include_attendance: bool = True,
) -> dict[int, MonthSummary]:
    start, end = _month_range(year, month)
    result: dict[int, MonthSummary] = {}
    if not employments:
        return result

    # Pairing never crosses a Prague day. Load the requested month once for all
    # rows, and keep group-only views completely independent of actual attendance.
    ids = [item.id for item in employments]
    events_by_day: dict[tuple[int, date], list[AttendanceEvent]] = defaultdict(list)
    attendance_by_day: dict[tuple[int, date], Attendance] = {}
    if include_attendance:
        for event in db.scalars(
            select(AttendanceEvent)
            .where(
                AttendanceEvent.employment_id.in_(ids),
                AttendanceEvent.occurred_at >= datetime.combine(start, time.min, PRAGUE_TIMEZONE),
                AttendanceEvent.occurred_at < datetime.combine(end, time.min, PRAGUE_TIMEZONE),
            )
            .order_by(
                AttendanceEvent.employment_id, AttendanceEvent.occurred_at, AttendanceEvent.id
            )
        ):
            events_by_day[event.employment_id, prague_now(event.occurred_at).date()].append(event)
        attendance_by_day = {
            (row.employment_id, row.date): row
            for row in db.scalars(
                select(Attendance).where(
                    Attendance.employment_id.in_(ids),
                    Attendance.date >= start,
                    Attendance.date < end,
                )
            )
        }
    plans = {
        (row.employment_id, row.date): row
        for row in db.scalars(
            select(ShiftPlan).where(
                ShiftPlan.employment_id.in_(ids), ShiftPlan.date >= start, ShiftPlan.date < end
            )
        )
    }
    stored = (
        {
            (row.employment_id, row.metric_date, row.source): row
            for row in db.scalars(
                select(EmploymentDailyTimeMetric).where(
                    EmploymentDailyTimeMetric.employment_id.in_(ids),
                    EmploymentDailyTimeMetric.metric_date >= start,
                    EmploymentDailyTimeMetric.metric_date < end,
                )
            )
        }
        if use_persisted
        else {}
    )
    for employment in employments:
        days: list[DaySummary] = []
        worked_values: list[DailyMetrics] = []
        planned_values: list[DailyMetrics] = []
        status_values: list[DayStatusMetrics] = []
        for offset in range((end - start).days):
            day = start + timedelta(days=offset)
            day_events = events_by_day.get((employment.id, day), [])
            closed_event_ids = paired_event_ids(day_events) if day_events else set()
            attendance_row = attendance_by_day.get((employment.id, day))
            plan_row = plans.get((employment.id, day))
            effective_status = (
                attendance_row.status
                if attendance_row is not None and attendance_row.status
                else plan_row.status
                if plan_row is not None
                else None
            )
            day_status_metrics = calculate_day_status_metrics(employment, effective_status)
            worked = None
            if include_attendance:
                worked = (
                    _stored_metrics(
                        stored.get((employment.id, day, DailyMetricSource.ATTENDANCE)), employment
                    )
                    if use_persisted
                    else calculate_daily_metrics(employment, day, pair_events(day_events))
                )
            planned = (
                _stored_metrics(
                    stored.get((employment.id, day, DailyMetricSource.SHIFT_PLAN)), employment
                )
                if use_persisted
                else calculate_daily_metrics(
                    employment, day, shift_plan_intervals([plan_row]) if plan_row else []
                )
            )
            if worked is not None:
                worked_values.append(worked)
            if planned is not None:
                planned_values.append(planned)
            status_values.append(day_status_metrics)
            worked_state = (
                "complete"
                if day_events and all(event.id in closed_event_ids for event in day_events)
                else "incomplete"
                if day_events
                else "empty"
            )
            days.append(
                DaySummary(
                    day,
                    attendance_row,
                    day_events,
                    plan_row,
                    effective_status,
                    worked,
                    planned,
                    worked_state,
                    "complete" if planned and planned.total.minutes else "empty",
                    day_status_metrics,
                )
            )
        result[employment.id] = MonthSummary(
            days,
            {
                key: _sum(worked_values, key)
                for key in ("total", "afternoon", "night", "weekend", "public_holiday")
            }
            if worked_values
            else None,
            {
                key: _sum(planned_values, key)
                for key in ("total", "afternoon", "night", "weekend", "public_holiday")
            }
            if planned_values
            else None,
            {key: _sum_status(status_values, key) for key in STATUS_METRIC_KEYS},
        )
    return result


def build_month_summary(
    db: Session,
    *,
    employment: Employment,
    year: int,
    month: int,
    use_persisted: bool = True,
) -> MonthSummary:
    return build_month_summaries(
        db,
        employments=[employment],
        year=year,
        month=month,
        use_persisted=use_persisted,
    )[employment.id]


def is_czech_holiday(day: date) -> bool:
    return is_czech_public_holiday(day)
