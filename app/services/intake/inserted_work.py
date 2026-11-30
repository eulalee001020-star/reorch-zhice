"""Compile planner-approved rush orders and rework into the existing route model."""

from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, ValidationError

from app.models.base import ReOrchModel
from app.models.enums import IncidentType
from app.models.incident import Incident
from app.models.schedule import Operation, ScheduleSnapshot, WorkOrder

INSERTED_WORK_TYPES = {IncidentType.RUSH_ORDER.value, IncidentType.QUALITY_REWORK.value}
Identifier = Annotated[str, StringConstraints(min_length=1)]


class RecoveryInputError(ValueError):
    """The structured event cannot safely be applied to the schedule."""


class RouteStep(ReOrchModel):
    operation_id: Identifier
    resource_id: Identifier
    duration_minutes: int = Field(gt=0)
    material_ready_at: AwareDatetime


class ApprovedWork(ReOrchModel):
    schedule_snapshot_id: UUID
    approval_ref: Identifier


class RushOrder(ApprovedWork):
    product_name: Identifier
    due_date: AwareDatetime
    priority: int = Field(default=5, ge=1, le=10)
    route: list[RouteStep] = Field(min_length=1)


class QualityRework(ApprovedWork):
    after_operation_id: Identifier
    rework: RouteStep


def parse_inserted_work(
    incident_type: str, raw_payload: dict | None
) -> RushOrder | QualityRework | None:
    model = {
        IncidentType.RUSH_ORDER.value: RushOrder,
        IncidentType.QUALITY_REWORK.value: QualityRework,
    }.get(incident_type)
    if model is None:
        return None
    try:
        return model.model_validate(raw_payload or {})
    except ValidationError as exc:
        fields = [".".join(map(str, item["loc"])) for item in exc.errors()]
        raise RecoveryInputError(f"Invalid approved work fields: {', '.join(fields)}") from exc


def insert_approved_work(
    incident: Incident, snapshot: ScheduleSnapshot
) -> tuple[ScheduleSnapshot, list[dict]]:
    event = parse_inserted_work(incident.incident_type, incident.raw_payload)
    if event is None:
        return snapshot, []
    if event.schedule_snapshot_id != snapshot.snapshot_id or (
        incident.workshop_id and incident.workshop_id != snapshot.workshop_id
    ):
        raise RecoveryInputError("The incident does not match the approved schedule snapshot")

    work_orders = {item.work_order_id: item for item in snapshot.work_orders}
    existing = {op.operation_id: op for order in work_orders.values() for op in order.operations}
    raw = dict(snapshot.raw_data or {})
    resources = {op.resource_id for op in existing.values()} | {
        row.get("resource_id") for row in raw.get("resources") or []
    }
    route = event.route if isinstance(event, RushOrder) else [event.rework]
    new_ids = [step.operation_id for step in route]
    if len(set(new_ids)) != len(new_ids) or set(new_ids).intersection(existing):
        raise RecoveryInputError("Inserted operations must have unique, new operation IDs")
    if any(step.resource_id not in resources for step in route):
        raise RecoveryInputError("Assigned resource is absent from the schedule snapshot")

    order_id = incident.resource_id
    decision_time = incident.occurred_at
    if (
        snapshot.captured_at.utcoffset() is None
        or decision_time.utcoffset() is None
        or any(
            moment.utcoffset() is None
            for op in existing.values()
            for moment in (op.start_time, op.end_time)
        )
    ):
        raise RecoveryInputError(
            "Inserted work requires timezone-aware incident and schedule times"
        )
    if isinstance(event, RushOrder):
        if order_id in work_orders or event.due_date <= decision_time:
            raise RecoveryInputError("A rush order needs a new work-order ID and a future due date")
        # Append on the current queue for a reproducible comparison baseline.
        tail = max([decision_time, *(op.end_time for op in existing.values())])
        operations = []
        for index, step in enumerate(route):
            op = _operation(step, order_id, tail, new_ids[max(index - 1, 0) : index])
            op.successor_ids = new_ids[index + 1 : index + 2]
            operations.append(op)
            tail = op.end_time
        raw["urgent_order_constraints"] = [
            *(raw.get("urgent_order_constraints") or []),
            {
                "work_order_id": order_id,
                "due_time": event.due_date,
                "priority_boost": event.priority,
                "customer_service_approved": True,
                "source_ref": event.approval_ref,
            },
        ]
        work_orders[order_id] = WorkOrder(
            work_order_id=order_id,
            product_name=event.product_name,
            due_date=event.due_date,
            priority=event.priority,
            operations=operations,
        )
    else:
        order = work_orders.get(order_id)
        source = existing.get(event.after_operation_id)
        if order is None or source is None or source.work_order_id != order_id:
            raise RecoveryInputError(
                "Rework must reference an operation on the affected work order"
            )
        if any(item not in existing for item in source.successor_ids):
            raise RecoveryInputError(
                "Rework source references an operation absent from the snapshot"
            )
        successors = [
            op
            for op in existing.values()
            if source.operation_id in op.predecessor_ids or op.operation_id in source.successor_ids
        ]
        if source.end_time > decision_time or any(
            op.start_time < decision_time for op in successors
        ):
            raise RecoveryInputError(
                "Rework requires completed source work and unstarted successors"
            )
        added = _operation(event.rework, order_id, decision_time, [source.operation_id])
        added.successor_ids = [op.operation_id for op in successors]
        for key, order in work_orders.items():
            operations = []
            for op in order.operations:
                if op.operation_id == source.operation_id:
                    retained = [
                        item for item in op.successor_ids if item not in added.successor_ids
                    ]
                    op = op.model_copy(update={"successor_ids": [*retained, added.operation_id]})
                elif op.operation_id in added.successor_ids:
                    op = op.model_copy(
                        update={"predecessor_ids": [*op.predecessor_ids, added.operation_id]}
                    )
                operations.append(op)
            if key == order_id:
                operations.append(added)
            work_orders[key] = order.model_copy(update={"operations": operations})

    # Explicit resource assignments are part of the approved route.
    raw["work_orders"] = [
        *(raw.get("work_orders") or []),
        {
            "work_order_id": order_id,
            "operations": [
                {"operation_id": step.operation_id, "eligible_resources": [step.resource_id]}
                for step in route
            ],
        },
    ]
    release_rows = [
        {
            "operation_id": step.operation_id,
            "release_at": max(decision_time, step.material_ready_at),
            "source_ref": event.approval_ref,
        }
        for step in route
    ]
    return snapshot.model_copy(
        update={"work_orders": list(work_orders.values()), "raw_data": raw}
    ), release_rows


def _operation(
    step: RouteStep, order_id: str, start: datetime, predecessor_ids: list[str]
) -> Operation:
    return Operation(
        operation_id=step.operation_id,
        work_order_id=order_id,
        resource_id=step.resource_id,
        start_time=start,
        end_time=start + timedelta(minutes=step.duration_minutes),
        predecessor_ids=predecessor_ids,
    )
