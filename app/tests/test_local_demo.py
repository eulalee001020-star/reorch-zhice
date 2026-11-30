"""The dependency-free demo path must keep working end to end.

Besides walking the loop, these tests check the physical facts a recovery
plan has to respect. A plan that schedules work on a machine while it is down,
rewrites work that already happened, or starts an operation before its
material is usable is wrong no matter how good its score looks.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import pytest_asyncio

from app.main import app
from app.services.validation.local_demo import reset_in_memory_state, walk, walk_material


@pytest.fixture(autouse=True)
def _isolated_state():
    reset_in_memory_state()
    yield
    reset_in_memory_state()


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://local-demo",
        headers={"X-API-Key": "planner-key-001"},
        timeout=300,
    ) as http:
        yield http


def _stored(incident_id: str):
    from app.api.analysis import _snapshot_store
    from app.api.incidents import _incident_store
    from app.api.solver import _candidate_plans_store

    snapshot = next(iter(_snapshot_store.values()))
    return _incident_store[incident_id], snapshot, _candidate_plans_store[incident_id]


def _assert_history_untouched(snapshot, plans, decision_time: datetime) -> None:
    original = {op.operation_id: op for wo in snapshot.work_orders for op in wo.operations}
    for plan in plans:
        for work_order in plan.schedule_detail.work_orders:
            for operation in work_order.operations:
                before = original[operation.operation_id]
                if before.end_time <= decision_time:
                    assert operation.start_time == before.start_time, operation.operation_id
                    assert operation.resource_id == before.resource_id, operation.operation_id
                elif operation.start_time != before.start_time:
                    assert operation.start_time >= decision_time, operation.operation_id


@pytest.mark.asyncio
async def test_equipment_scenario_respects_the_outage(client) -> None:
    result = await walk(client)
    incident, snapshot, plans = _stored(result.incident_id)

    assert result.violations == 0
    assert result.checked_constraints
    assert result.decision_record_id
    assert all(plan.feasibility_status == "feasible" for plan in plans)

    down_from = incident.occurred_at
    down_until = down_from + timedelta(minutes=240)
    for plan in plans:
        for work_order in plan.schedule_detail.work_orders:
            for operation in work_order.operations:
                if operation.resource_id != incident.resource_id:
                    continue
                overlaps = operation.start_time < down_until and operation.end_time > down_from
                assert not overlaps, f"{operation.operation_id} runs on the failed machine"
    _assert_history_untouched(snapshot, plans, down_from)


@pytest.mark.asyncio
async def test_equipment_replan_beats_waiting(client) -> None:
    result = await walk(client)
    assert result.strategy_type == "global_reschedule"
    assert result.risk_distribution["breach"] >= 1
    baseline = result.baseline
    assert baseline is not None and baseline.delayed_orders >= 1
    assert not result.recommended.is_baseline
    assert result.recommended.delayed_orders < baseline.delayed_orders


@pytest.mark.asyncio
async def test_material_scenario_offers_wait_and_substitute(client) -> None:
    result = await walk_material(client)
    incident, snapshot, plans = _stored(result.incident_id)

    options = {c.material_option for c in result.candidates if not c.is_baseline}
    assert options == {"wait_for_supply", "approved_substitute"}
    assert result.recommended.material_option == "approved_substitute"
    assert result.recommended.delayed_orders == 0
    assert result.baseline is not None and result.baseline.delayed_orders >= 1
    assert result.violations == 0
    assert len(result.supply_summary) == 2
    _assert_history_untouched(snapshot, plans, incident.occurred_at)


@pytest.mark.asyncio
async def test_material_wait_plan_does_not_start_before_the_new_arrival(client) -> None:
    result = await walk_material(client)
    _incident, _snapshot, plans = _stored(result.incident_id)
    # New promise 2026-05-15 09:00 plus 60 minutes of incoming inspection.
    usable_at = datetime.fromisoformat("2026-05-15T10:00:00+08:00")
    waiting = [
        plan
        for plan in plans
        if plan.solver_chain.key_parameters.get("material_option") == "wait_for_supply"
    ]
    assert waiting
    for plan in waiting:
        assembly = next(
            operation
            for work_order in plan.schedule_detail.work_orders
            for operation in work_order.operations
            if operation.operation_id == "OP-DEMO-006-30"
        )
        assert assembly.start_time >= usable_at


@pytest.mark.asyncio
async def test_rush_order_uses_the_approved_snapshot_and_meets_the_due_date(client) -> None:
    from app.api.analysis import _snapshot_store
    from app.api.solver import _candidate_plans_store
    from app.models.schedule import ScheduleSnapshot
    from app.services.validation.local_demo import walk_rush

    # The approved snapshot is neither the first import nor the latest by time.
    decoy = ScheduleSnapshot(
        captured_at=datetime.fromisoformat("2026-05-15T10:00:00+08:00"), workshop_id="OTHER"
    )
    _snapshot_store[str(decoy.snapshot_id)] = decoy

    result = await walk_rush(client)
    assert result.violations == 0
    assert result.decision_record_id
    assert result.baseline is not None and result.baseline.delayed_orders == 1
    assert result.recommended.delayed_orders == 0
    assert not result.recommended.is_baseline
    for plan in _candidate_plans_store[result.incident_id]:
        order = next(
            o for o in plan.schedule_detail.work_orders if o.work_order_id == "WO-DEMO-RUSH"
        )
        machine, quality = order.operations
        assert machine.start_time >= datetime.fromisoformat("2026-05-14T13:20:30+08:00")
        assert machine.resource_id == "M-03"
        assert quality.start_time >= machine.end_time


@pytest.mark.asyncio
async def test_rework_blocks_downstream_and_cannot_shorten_approved_step(client) -> None:
    from app.services.validation.local_demo import walk_rework

    result = await walk_rework(client)
    incident, snapshot, plans = _stored(result.incident_id)
    assert result.violations == 0
    assert result.decision_record_id

    original = {op.operation_id for order in snapshot.work_orders for op in order.operations}
    assert "REWORK-001" not in original
    for plan in plans:
        if not plan.constraint_report.is_feasible:
            continue
        operations = {
            op.operation_id: op
            for order in plan.schedule_detail.work_orders
            for op in order.operations
        }
        source, rework, successor = (
            operations[op_id] for op_id in ("OP-DEMO-001-30", "REWORK-001", "OP-DEMO-001-40")
        )
        assert source.end_time == incident.occurred_at
        assert rework.start_time >= datetime.fromisoformat("2026-05-14T16:30:00+08:00")
        assert successor.start_time >= rework.end_time

    chosen = next(plan for plan in plans if str(plan.plan_id) == result.recommended_plan_id)
    rework = next(
        op
        for order in chosen.schedule_detail.work_orders
        for op in order.operations
        if op.operation_id == "REWORK-001"
    )
    response = await client.post(
        f"/api/v1/incidents/{result.incident_id}/confirm",
        json={
            "action": "accept_with_adjustment",
            "selected_plan_id": result.recommended_plan_id,
            "adjustments": [
                {
                    "operation_id": "REWORK-001",
                    "new_end_time": (rework.end_time - timedelta(minutes=10)).isoformat(),
                }
            ],
        },
    )
    assert response.status_code == 400
    assert "approved duration" in response.text
    response = await client.post(
        f"/api/v1/incidents/{result.incident_id}/sandbox-writeback",
        json={"decision_record_id": result.decision_record_id},
    )
    assert response.status_code == 200
    assert any(item["operation_id"] == "REWORK-001" for item in response.json()["instructions"])
    response = await client.post(
        f"/api/v1/incidents/{result.incident_id}/sandbox-writeback",
        json={
            "decision_record_id": result.decision_record_id,
            "dry_run": False,
        },
    )
    assert response.status_code == 409
    assert "drafts only" in response.text


@pytest.mark.asyncio
async def test_rush_and_rework_text_need_approved_event_fields(client) -> None:
    for text, incident_type in (
        ("客户急单插单", "urgent_order_insert"),
        ("首件超差要求返工", "quality_rework"),
    ):
        response = await client.post("/api/v1/agents/incident/understand", json={"text": text})
        assert response.is_success
        parsed = response.json()
        assert parsed["incident_type"] == incident_type
        assert parsed["requires_human_confirmation"]
        assert parsed["incident_create_request"] is None

    response = await client.post(
        "/api/v1/incidents",
        json={
            "incident_type": "rush_order",
            "occurred_at": "2026-05-14T13:10:00+08:00",
            "resource_id": "WO-NEW",
            "report_source": "manual",
        },
    )
    assert response.status_code == 422
    assert "approval_ref" in response.text


@pytest.mark.asyncio
async def test_agent_routes_approved_rework_through_the_same_solver(client) -> None:
    from app.api.analysis import _snapshot_store
    from app.models.schedule import ScheduleSnapshot
    from app.services.validation.local_demo import seed_approved_work

    incident_id = await seed_approved_work(client, "rework")
    approved_snapshot_id = next(iter(_snapshot_store))
    other_snapshot = ScheduleSnapshot(
        workshop_id="OTHER", captured_at=datetime.fromisoformat("2026-05-15T12:00:00+08:00")
    )
    _snapshot_store[str(other_snapshot.snapshot_id)] = other_snapshot

    response = await client.post("/api/v1/agents/decision-flow", json={"incident_id": incident_id})
    assert response.status_code == 200, response.text
    flow = response.json()
    assert flow["impact_report"]["schedule_snapshot_id"] == approved_snapshot_id
    assert flow["requires_human_confirmation"]
    assert flow["recommendation"], flow["trace"]
    assert any(
        plan["solver_chain"]["key_parameters"].get("approval_ref") == "synthetic-approval:rework"
        for plan in flow["candidate_plans"]
    )
