"""Bounded MCP projections over the same authorization and calculations as Docházka."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import PortalUserAuth
from app.api.errors import raise_api_error
from app.api.v1.admin_attendance import _employment as admin_employment
from app.api.v1.attendance import (
    AttendanceEventOut,
    AttendanceMonthOut,
    MetricOut,
    _build_month,
    get_month_attendance,
    get_month_employments,
)
from app.api.v1.shift_plan import (
    GroupOptionOut,
    _accessible_group,
    _month_range,
    build_group_shift_plan_month,
    portal_list_shift_plan_groups,
)
from app.db.models import Employment, EmploymentGroup, IntegrationClient, PortalUser
from app.services.employment_access import employment_overlaps_month
from app.services.employment_groups import get_group


@dataclass(frozen=True)
class AttendanceReader:
    manager: bool
    member: PortalUserAuth | None = None

    def require_member(self) -> PortalUserAuth:
        if self.member is None:
            raise_api_error(403, "attendance_scope_denied", "Přístup k docházce nebyl ověřen.")
        return self.member


class EmploymentChoice(BaseModel):
    id: int
    user_id: int
    label: str
    employment_type: str
    start_date: date
    end_date: date | None


class EmploymentPage(BaseModel):
    items: list[EmploymentChoice]
    next_after: int | None = None


class AttendanceDay(BaseModel):
    date: str
    worked_minutes: int | None
    status: str | None
    event_count: int
    events: list[AttendanceEventOut] | None = None


class AttendanceMonth(BaseModel):
    employment_id: int
    employment_label: str
    year: int
    month: int
    worked_minutes: int | None
    planned_hours: float
    attendance_locked: bool
    shift_plan_locked: bool
    days: list[AttendanceDay] | None = None


class GroupPage(BaseModel):
    groups: list[GroupOptionOut]
    next_after: int | None = None


class GroupShift(BaseModel):
    date: str
    arrival_time: str | None
    departure_time: str | None
    planned_status: str | None


class GroupMemberPlan(BaseModel):
    employment_id: int
    label: str
    planned_minutes: int
    planned_hours: float
    is_own_employment: bool
    locked: bool
    shifts: list[GroupShift]


class GroupPlanPage(BaseModel):
    group_id: int
    name: str
    year: int
    month: int
    items: list[GroupMemberPlan]
    next_after: int | None = None


def _minutes(metrics: dict[str, MetricOut | None] | None) -> int | None:
    total = metrics.get("total") if metrics else None
    return total.minutes if total is not None else None


def _check_day(day: date | None, year: int, month: int) -> None:
    if day is not None and (day.year, day.month) != (year, month):
        raise_api_error(400, "day_outside_month", "Datum musí patřit do vybraného měsíce.")


def month_report(
    db: Session, reader: AttendanceReader, employment_id: int, year: int, month: int
) -> AttendanceMonthOut:
    if reader.manager:
        employment = admin_employment(db, employment_id)
        start, end = _month_range(year, month)
        if not employment_overlaps_month(employment, start, end):
            raise_api_error(404, "employment_not_active_in_month", "Úvazek není v měsíci aktivní.")
        report = _build_month(db, employment, year, month)
    else:
        report = get_month_attendance(employment_id, year, month, db, reader.require_member())
    return report


def attendance_month(
    db: Session,
    reader: AttendanceReader,
    employment_id: int,
    year: int,
    month: int,
    *,
    include_days: bool,
    day: date | None,
) -> AttendanceMonth:
    _check_day(day, year, month)
    report = month_report(db, reader, employment_id, year, month)
    days = None
    if include_days or day is not None:
        days = [
            AttendanceDay(
                date=entry.date,
                worked_minutes=_minutes(entry.worked),
                status=entry.effective_status,
                event_count=len(entry.events),
                events=entry.events if day is not None else None,
            )
            for entry in report.days
            if day is None or entry.date == day.isoformat()
        ]
    return AttendanceMonth(
        employment_id=report.employment_id,
        employment_label=report.employment_label,
        year=year,
        month=month,
        worked_minutes=_minutes(report.worked),
        planned_hours=report.planned_hours,
        attendance_locked=report.attendance_locked,
        shift_plan_locked=report.shift_plan_locked,
        days=days,
    )


def employments(
    db: Session,
    reader: AttendanceReader,
    year: int,
    month: int,
    *,
    user_id: int | None,
    after: int,
    limit: int,
) -> EmploymentPage:
    if reader.manager:
        start, end = _month_range(year, month)
        statement = (
            select(Employment, PortalUser.name)
            .join(PortalUser)
            .where(
                PortalUser.is_active.is_(True),
                Employment.id > after,
                Employment.start_date < end,
                Employment.end_date.is_(None) | (Employment.end_date >= start),
            )
            .order_by(Employment.id)
            .limit(limit + 1)
        )
        if user_id is not None:
            statement = statement.where(Employment.user_id == user_id)
        choices = [
            EmploymentChoice(
                id=item.id,
                user_id=item.user_id,
                label=f"{name} — {item.title}",
                employment_type=item.employment_type.value,
                start_date=item.start_date,
                end_date=item.end_date,
            )
            for item, name in db.execute(statement)
        ]
    else:
        member = reader.require_member()
        if user_id is not None and member.user.id != user_id:
            raise_api_error(403, "attendance_scope_denied", "Žádaný účet není ve tvém rozsahu.")
        choices = [
            EmploymentChoice(
                id=item.id,
                user_id=item.user_id,
                label=item.label,
                employment_type=item.employment_type,
                start_date=date.fromisoformat(item.start_date),
                end_date=date.fromisoformat(item.end_date) if item.end_date else None,
            )
            for item in get_month_employments(year, month, db, member)
            if item.id > after
        ]
        choices.sort(key=lambda item: item.id)
    return EmploymentPage(
        items=choices[:limit], next_after=choices[limit - 1].id if len(choices) > limit else None
    )


def groups(
    db: Session, reader: AttendanceReader, year: int, month: int, *, after: int, limit: int
) -> GroupPage:
    if reader.manager:
        choices = [
            GroupOptionOut(id=group.id, name=group.name)
            for group in db.scalars(
                select(EmploymentGroup)
                .where(EmploymentGroup.id > after)
                .order_by(EmploymentGroup.id)
                .limit(limit + 1)
            )
        ]
    else:
        choices = portal_list_shift_plan_groups(year, month, db, reader.require_member()).groups
    page = sorted((group for group in choices if group.id > after), key=lambda group: group.id)
    return GroupPage(
        groups=page[:limit], next_after=page[limit - 1].id if len(page) > limit else None
    )


def group_month(
    db: Session,
    reader: AttendanceReader,
    group_id: int,
    year: int,
    month: int,
    *,
    day: date | None,
    after: int,
    limit: int,
) -> GroupPlanPage:
    _check_day(day, year, month)
    if reader.manager:
        group = get_group(db, group_id)
        if group is None:
            raise_api_error(404, "group_not_found", "Skupina nebyla nalezena.")
    else:
        start, end = _month_range(year, month)
        group = _accessible_group(
            db, group_id=group_id, auth=reader.require_member(), month_start=start, month_end=end
        )
    plan = build_group_shift_plan_month(
        db, group, year, month, viewer=None if reader.manager else reader.require_member()
    )
    rows = sorted(
        (row for row in plan.rows if row.employment_id > after), key=lambda row: row.employment_id
    )
    items = [
        GroupMemberPlan(
            employment_id=row.employment_id,
            label=row.display_label,
            planned_minutes=row.planned_minutes,
            planned_hours=row.planned_hours,
            is_own_employment=row.is_own_employment,
            locked=row.shift_plan_locked,
            shifts=[
                GroupShift(
                    date=entry.date,
                    arrival_time=entry.arrival_time,
                    departure_time=entry.departure_time,
                    planned_status=entry.status,
                )
                for entry in row.days
                if (day is None or entry.date == day.isoformat())
                and (
                    entry.arrival_time is not None
                    or entry.departure_time is not None
                    or entry.status is not None
                )
            ],
        )
        for row in rows[:limit]
    ]
    return GroupPlanPage(
        group_id=plan.group_id,
        name=plan.group_name,
        year=year,
        month=month,
        items=items,
        next_after=rows[limit - 1].employment_id if len(rows) > limit else None,
    )


class SheetPage(AttendanceMonthOut):
    year: int
    month: int
    next_after_day: int | None


def sheet_page(
    db: Session,
    reader: AttendanceReader,
    employment_id: int,
    year: int,
    month: int,
    after_day: int,
    limit: int,
) -> SheetPage:
    report = month_report(db, reader, employment_id, year, month)
    days = report.days[after_day : after_day + limit]
    end = after_day + len(days)
    return SheetPage(
        **report.model_dump(exclude={"days"}),
        year=year,
        month=month,
        days=days,
        next_after_day=end if end < len(report.days) else None,
    )


class PlanDay(BaseModel):
    date: str
    arrival_time: str | None
    departure_time: str | None
    planned_status: str | None
    effective_status: str | None
    is_within_employment_period: bool
    planned_state: str
    status_metrics: dict[str, MetricOut | None]
    planned: dict[str, MetricOut | None] | None


class PersonalPlan(BaseModel):
    employment_id: int
    employment_label: str
    year: int
    month: int
    shift_plan_locked: bool
    display_metrics: list[str]
    planned_hours: float
    planned: dict[str, MetricOut | None] | None
    status_metrics: dict[str, MetricOut | None]
    days: list[PlanDay]


def personal_plan(
    db: Session,
    reader: AttendanceReader,
    employment_id: int,
    year: int,
    month: int,
    day: date | None,
) -> PersonalPlan:
    _check_day(day, year, month)
    report = month_report(db, reader, employment_id, year, month)
    return PersonalPlan(
        employment_id=employment_id,
        employment_label=report.employment_label,
        year=year,
        month=month,
        shift_plan_locked=report.shift_plan_locked,
        display_metrics=report.display_metrics,
        planned_hours=report.planned_hours,
        planned=report.planned,
        status_metrics=report.status_metrics,
        days=[
            PlanDay(
                date=item.date,
                arrival_time=item.planned_arrival_time,
                departure_time=item.planned_departure_time,
                planned_status=item.planned_status,
                effective_status=item.effective_status,
                is_within_employment_period=item.is_within_employment_period,
                planned=item.planned,
                status_metrics=item.status_metrics,
                planned_state=item.planned_state,
            )
            for item in report.days
            if day is None or item.date == day.isoformat()
        ],
    )


class Preview(BaseModel):
    variant: Literal["detail", "summary", "plan"]
    user_name: str
    employment_title: str
    employment_type: str
    start_date: date
    end_date: date | None
    sheet: SheetPage | PersonalPlan
    print_capacity_exceeded: bool
    overflow_days: list[str]
    csv_tool: Literal["attendance_report_export"] | None


def print_preview(
    db: Session,
    employment_id: int,
    year: int,
    month: int,
    variant: Literal["detail", "summary", "plan"],
    after_day: int,
    limit: int,
) -> Preview:
    employment = admin_employment(db, employment_id)
    reader = AttendanceReader(manager=True)
    sheet: SheetPage | PersonalPlan
    overflow: list[str] = []
    if variant == "plan":
        sheet = personal_plan(db, reader, employment_id, year, month, None)
    else:
        sheet = sheet_page(db, reader, employment_id, year, month, 0, 31)
        if variant == "summary":
            sheet.days = []
        else:
            overflow = [item.date for item in sheet.days if len(item.events) > 8]
            end = after_day + limit
            sheet.next_after_day = end if end < len(sheet.days) else None
            sheet.days = sheet.days[after_day:end]
    return Preview(
        variant=variant,
        user_name=employment.user.name,
        employment_title=employment.title,
        start_date=employment.start_date,
        end_date=employment.end_date,
        employment_type=employment.employment_type.value,
        sheet=sheet,
        print_capacity_exceeded=bool(overflow),
        overflow_days=overflow,
        csv_tool="attendance_report_export" if overflow else None,
    )


class Selection(BaseModel):
    year: int
    month: int
    employment_ids: list[int]


class Overview(BaseModel):
    users: int | None
    active_users: int | None
    clients: int
    active_clients: int
    environment: str | None
    backend_deploy_tag: str | None
    timezone: str = "Europe/Prague"
    namespace: str = "/api/v1"
    ok: bool = True


def overview(db: Session, *, owner: bool, environment: str | None, tag: str | None) -> Overview:
    # Only the central owner can read the users endpoint on the attendance dashboard.
    users = active_users = None
    if owner:
        users, active_users = db.execute(
            select(
                func.count(PortalUser.id),
                func.count(PortalUser.id).filter(PortalUser.is_active.is_(True)),
            )
        ).one()
    clients, active = db.execute(
        select(
            func.count(IntegrationClient.id),
            func.count(IntegrationClient.id).filter(
                IntegrationClient.status == "ACTIVE",
                IntegrationClient.expires_at.is_(None)
                | (IntegrationClient.expires_at > datetime.now(UTC)),
            ),
        )
    ).one()
    return Overview(
        users=users,
        active_users=active_users,
        clients=clients,
        active_clients=active,
        environment=environment,
        backend_deploy_tag=tag,
    )


class IntegrationGuide(BaseModel):
    namespace: str
    endpoints: list[str]
    authentication: str
    pagination: str
    errors: dict[str, str]


def integration_guide() -> IntegrationGuide:
    from fastapi.routing import APIRoute

    from app.api.v1.integration import router

    return IntegrationGuide(
        namespace=router.prefix,
        endpoints=sorted(
            f"{method} {route.path}"
            for route in router.routes
            if isinstance(route, APIRoute)
            for method in (route.methods or set())
        ),
        authentication="Samostatný integrační token s přidělenými právy. OpenAPI vyžaduje čtení schématu.",
        pagination="Seznamy používají neprůhledný cursor. Platí oprávnění, datový rozsah a limity klienta.",
        errors={
            "400": "Neplatný vstup",
            "401": "Neplatný nebo chybějící token",
            "403": "Nedostatečná oprávnění",
            "409": "Konflikt změny",
            "423": "Zamčené období",
            "429": "Překročený limit",
        },
    )
