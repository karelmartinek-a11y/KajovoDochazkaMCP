"""Parity of the shipped CML UI and its role-bound Streamable HTTP catalogs."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.orm import sessionmaker

from app.api.attendance_mcp import (
    ADMIN_READ_TOOLS,
    ADMIN_WRITE_TOOLS,
    EMAIL_TOOLS,
    MANAGE_TOOLS,
    PREFERENCE_TOOLS,
    TEMPLATE_TOOLS,
)
from app.db.models import Employment, EmploymentType
from app.security.attendance_oauth import ORIGIN, OWNER
from tests.test_attendance_mcp import _client, _prepare, _signed

PERIOD = {"year": 2026, "month": 10}
ROOT = Path(__file__).resolve().parents[1]


def catalog():
    return json.loads((ROOT / "docs/current-state-manifest.yaml").read_text())["attendance_mcp"]


def view_tools(*, member=False):
    ui = json.loads((ROOT / "app/web_ui/ui-manifest.json").read_text())["views"]
    mapping = catalog()["views"]
    assert {view["id"] for view in ui} == mapping.keys()
    return {tool for view in ui if not member or not view["admin"] for tool in mapping[view["id"]]}


def operation():
    return {"operation_id": str(uuid4())}


@pytest.fixture
def signed_sdk(tmp_path, monkeypatch):
    client, db, user = _client()
    try:
        own = user.employments[0]
        own.automatic_breaks_enabled = False
        for title in ("Reception", "Kitchen"):
            db.add(
                Employment(
                    user=user,
                    title=title,
                    employment_type=EmploymentType.WORK_CONTRACT,
                    start_date=date(2026, 1, 1),
                    workload_fraction=1,
                    night_hours_enabled=True,
                )
            )
        db.commit()
        own_id = own.id
        db.close()

        @asynccontextmanager
        async def connect(*, email=None, member=False):
            app, mcp, key = _prepare(monkeypatch, tmp_path, sessionmaker(bind=db.get_bind()))
            mcp.version_info = lambda: ("test", "synthetic")
            claims = {"sub": OWNER, "role": "admin"}
            path = "/cml-web/mcp"
            if email is not None:
                path = "/cml-web/api/attendance-email/mcp"
                claims["grant"] = {"contract": "attendance-email/1", "dataScope": email}
            elif member:
                claims = {
                    "sub": "user:" + str(uuid4()),
                    "role": "member",
                    "nativeId": "1",
                    "grant": {
                        "contract": "kajovo-web-grant/1",
                        "permissions": ["attendance.self"],
                        "dataScope": {"kind": "employments", "employmentIds": [str(own_id)]},
                    },
                }

            class Signed(httpx2.Auth):
                async def async_auth_flow(self, request):
                    body = await request.aread()
                    request.headers.update(
                        _signed(key, request.url.raw_path.decode(), request.method, body, **claims)
                    )
                    yield request

            async with (
                mcp.transport.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app), auth=Signed(), base_url=ORIGIN
                ) as http,
                streamable_http_client(ORIGIN + path, http_client=http) as (read, write, *_),
                ClientSession(read, write) as sdk,
            ):
                await sdk.initialize()
                yield sdk

        yield connect
    finally:
        client.close()
        db.close()


async def ok(sdk, name, args=None):
    value = await sdk.call_tool(name, args or {})
    assert not value.is_error, value.content
    return value.structured_content


def test_sheets_plan_prints_and_role_checks(signed_sdk):
    async def run():
        params = {**PERIOD, "employment_id": 1}
        async with signed_sdk() as sdk:
            names = {tool.name for tool in (await sdk.list_tools()).tools}
            assert names == view_tools()
            assert not names & EMAIL_TOOLS
            assert (await sdk.call_tool("attendance_email_templates_get", {})).is_error
            overview = await ok(sdk, "attendance_overview_get")
            assert overview["active_users"] == overview["users"] == 1
            assert overview["clients"] == 0 and overview["backend_deploy_tag"] == "synthetic"
            assert len((await ok(sdk, "attendance_integration_guide"))["endpoints"]) == 8
            assert (await ok(sdk, "shift_plan_selection_get", PERIOD))["employment_ids"] == [
                1,
                2,
                3,
            ]
            for selection in ([2, 1], [], [3]):
                args = {**operation(), **PERIOD, "employment_ids": selection}
                saved = await ok(sdk, "shift_plan_selection_set", args)
                assert saved == await ok(sdk, "shift_plan_selection_set", args)
                assert (await ok(sdk, "shift_plan_selection_get", PERIOD))[
                    "employment_ids"
                ] == selection
            sheet = await ok(sdk, "attendance_sheet_get", {**params, "limit": 2})
            assert len(sheet["days"]) == sheet["next_after_day"] == 2
            assert "night" in sheet["display_metrics"]
            page = await ok(sdk, "attendance_sheet_get", {**params, "after_day": 30})
            assert page["days"][0]["date"] == "2026-10-31" and page["next_after_day"] is None
            for variant, days in [("detail", 7), ("summary", 0), ("plan", 31)]:
                preview = await ok(sdk, "attendance_print_preview", {**params, "variant": variant})
                assert preview["start_date"] == "2026-01-01" and preview["end_date"] is None
                assert len(preview["sheet"]["days"]) == days
                assert not preview["print_capacity_exceeded"]
        async with signed_sdk(member=True) as sdk:
            visible = {tool.name for tool in (await sdk.list_tools()).tools}
            assert not visible & (ADMIN_READ_TOOLS | ADMIN_WRITE_TOOLS | EMAIL_TOOLS)
            assert visible == view_tools(member=True)
            assert MANAGE_TOOLS <= visible
            for name in ("attendance_sheet_get", "shift_plan_month_get"):
                assert (await ok(sdk, name, params))["employment_id"] == 1
                assert (await sdk.call_tool(name, {**params, "employment_id": 2})).is_error
            for name, args in [
                ("attendance_overview_get", {}),
                ("shift_plan_selection_get", PERIOD),
                ("attendance_print_preview", {**params, "variant": "summary"}),
                ("attendance_breaks_add", {**params, **operation(), "confirmed": True}),
                ("shift_plan_selection_set", {**operation(), **PERIOD, "employment_ids": []}),
            ]:
                assert (await sdk.call_tool(name, args)).is_error

    asyncio.run(run())


def test_bulk_verify_retry_and_missing_breaks(signed_sdk):
    async def run():
        async with signed_sdk() as sdk:
            params = {**PERIOD, "employment_id": 1}
            for target in ("attendance", "plan"):

                def entry(day):
                    return {**operation(), "employment_id": 1, "day": f"2026-10-{day:02d}"}

                args = {
                    "entries": [entry(2), entry(3)],
                    "target": target,
                    "arrival_time": "08:00",
                    "departure_time": "16:00",
                }
                saved = await ok(sdk, "attendance_batch_fill", args)
                assert saved["verified_count"] == 2, saved
                assert await ok(sdk, "attendance_batch_fill", args) == saved
                conflict = await ok(
                    sdk,
                    "attendance_batch_fill",
                    {**args, "arrival_time": "06:00", "entries": [entry(2), entry(4)]},
                )
                assert conflict["verified_count"] == 1
                assert "occupied" in conflict["items"][0]["error"]
                assert conflict["items"][1]["verified"]
            plan = await ok(sdk, "shift_plan_month_get", {**params, "day": "2026-10-02"})
            assert len(plan["days"]) == 1 and plan["days"][0]["arrival_time"] == "08:00"
            assert plan["planned_hours"] == 26
            before = await ok(sdk, "attendance_sheet_get", params)
            assert len(before["days"][1]["events"]) == 2
            args = {**params, **operation(), "confirmed": False}
            assert (await sdk.call_tool("attendance_breaks_add", args)).is_error
            args["confirmed"] = True
            breaks = await ok(sdk, "attendance_breaks_add", args)
            activity = await ok(sdk, "attendance_activity_list")
            assert activity["items"] and activity["items"][0]["status"] == "saved"
            older = await ok(
                sdk, "attendance_activity_list", {"cursor": str(activity["items"][0]["seq"])}
            )
            assert older["items"] == activity["items"][1:]
            assert (
                await sdk.call_tool("attendance_activity_list", {"cursor": str(2**63)})
            ).is_error
            assert breaks["counts"]["inserted_pairs"] == 3
            assert await ok(sdk, "attendance_breaks_add", args) == breaks
            assert (
                await ok(sdk, "attendance_operation_get", {"operation_id": args["operation_id"]})
                == breaks
            )
            after = await ok(sdk, "attendance_sheet_get", params)
            assert len(after["days"][1]["events"]) == 4
            assert after["worked"]["total"]["minutes"] < before["worked"]["total"]["minutes"]

        async with signed_sdk(member=True) as member:
            assert (await ok(member, "attendance_activity_list"))["items"] == []

    asyncio.run(run())


def test_group_atomic_edit_rolls_back_name_and_rejects_stale_membership(signed_sdk):
    async def run():
        async with signed_sdk() as sdk:
            created = await ok(
                sdk,
                "employment_group_create",
                {**operation(), "name": "First", "employment_ids": [1, 2]},
            )
            key = {"group_id": created["group_id"]}
            group = await ok(sdk, "employment_group_get", key)
            assert len(group["members"]) == 2
            args = {
                **operation(),
                **key,
                "expected_name": group["name"],
                "expected_membership_version": group["membership_version"],
                "name": "Second",
                "employment_ids": [1, 9999],
            }
            assert (await sdk.call_tool("employment_group_update", args)).is_error
            assert await ok(sdk, "employment_group_get", key) == group
            args["employment_ids"] = [1, 3]
            saved = await ok(sdk, "employment_group_update", args)
            assert saved == await ok(sdk, "employment_group_update", args)
            current = await ok(sdk, "employment_group_get", key)
            assert current["name"] == "Second" and current["employment_ids"] == [1, 3]
            assert (
                await sdk.call_tool(
                    "employment_group_update", {**args, **operation(), "expected_name": "Second"}
                )
            ).is_error

    asyncio.run(run())


def test_email_grants_are_separate_and_versioned(signed_sdk):
    async def run():
        for area in ["settings", "self", "users"]:
            scope = {"area": area}
            if area != "settings":
                scope["target"] = "owner"
            async with signed_sdk(email=scope) as sdk:
                names = {tool.name for tool in (await sdk.list_tools()).tools}
                assert names == set(catalog()["attendance-email/1"][area])
                assert names == (TEMPLATE_TOOLS if area == "settings" else PREFERENCE_TOOLS)
                assert (await sdk.call_tool("attendance_employments_list", PERIOD)).is_error
                if area == "settings":
                    assert (await sdk.call_tool("attendance_email_preference_get", {})).is_error
                    assert len(await ok(sdk, "attendance_email_templates_get")) == 3
                    args = {
                        **operation(),
                        "kind": "missing_arrival",
                        "subject": "Test",
                        "body": "Text",
                        "revision": 0,
                    }
                    name = "attendance_email_template_set"
                    saved = await ok(sdk, name, args)
                    assert saved == await ok(sdk, name, args)
                    assert (await sdk.call_tool(name, {**args, **operation()})).is_error
                    templates = await ok(sdk, "attendance_email_templates_get")
                    assert templates["missing_arrival"]["revision"] == 1
                else:
                    assert (await sdk.call_tool("attendance_email_templates_get", {})).is_error
                    mode = await ok(sdk, "attendance_email_preference_get")
                    args = {**operation(), "mode": "required", "revision": mode["revision"]}
                    if area == "self":
                        assert (
                            await sdk.call_tool("attendance_email_preference_set", args)
                        ).is_error
                        args["mode"] = "off"
                    saved = await ok(sdk, "attendance_email_preference_set", args)
                    assert saved["counts"]["revision"] == mode["revision"] + 1
                    assert (await ok(sdk, "attendance_email_preference_get"))["mode"] == args[
                        "mode"
                    ]

    asyncio.run(run())
