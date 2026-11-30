"""Impact Analysis & Strategy Selector API endpoints.

Validates: Requirements 2.6, 3.7, 18.4

Provides:
- GET  /api/v1/incidents/{incident_id}/impact-report — query impact report
- GET  /api/v1/incidents/{incident_id}/strategy — query strategy recommendation
- POST /api/v1/schedule-snapshots — import schedule snapshot (APS data import)
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.auth import CurrentUser, get_optional_current_user
from app.models.case import PreferenceProfile
from app.models.impact import ImpactReport
from app.models.incident import Incident
from app.models.schedule import ScheduleSnapshot
from app.models.strategy import StrategyRecommendation
from app.services.intake.inserted_work import RecoveryInputError, parse_inserted_work
from app.services.intake.recovery_flow import (
    DEFAULT_WAIT_MINUTES,
    analyze_incident_impact,
    expected_wait_minutes,
    prepare_for_incident,
)
from app.services.intake.recovery_planning import PreparedRecovery
from app.services.solver.strategy_selector import StrategySelector
from app.services.storage.persistence import (
    assign_snapshot_version,
    fetch_any_snapshot,
    fetch_impact_report,
    fetch_incident,
    fetch_snapshot,
    fetch_strategy_recommendation,
    persist_impact_report,
    persist_schedule_snapshot,
    persist_strategy_recommendation,
)
from app.services.supply.shortage import ShortageEventError

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis"])

# ---------------------------------------------------------------------------
# Local fallback caches used only when PostgreSQL is unavailable in dev/test.
# ---------------------------------------------------------------------------
_snapshot_store: dict[str, ScheduleSnapshot] = {}
_impact_report_cache: dict[str, ImpactReport] = {}
_strategy_cache: dict[str, StrategyRecommendation] = {}


async def current_snapshot() -> ScheduleSnapshot | None:
    """The schedule snapshot the loop is working on: the first one imported."""
    for snapshot in _snapshot_store.values():
        return snapshot
    snapshot = await fetch_any_snapshot()
    if snapshot is not None:
        _snapshot_store[str(snapshot.snapshot_id)] = snapshot
    return snapshot


async def approved_snapshot(incident: Incident) -> ScheduleSnapshot | None:
    """Read the exact snapshot pinned by a structured route approval."""
    approved = parse_inserted_work(incident.incident_type, incident.raw_payload)
    if approved is None:
        return None
    snapshot_id = approved.schedule_snapshot_id
    snapshot = _snapshot_store.get(str(snapshot_id))
    if snapshot is None:
        snapshot = await fetch_snapshot(snapshot_id)
        if snapshot is None:
            raise RecoveryInputError("Approved schedule snapshot is unavailable")
        _snapshot_store[str(snapshot_id)] = snapshot
    return snapshot


async def snapshot_for_incident(incident: Incident) -> ScheduleSnapshot | None:
    try:
        return await approved_snapshot(incident) or await current_snapshot()
    except RecoveryInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def prepare_incident_recovery(
    incident: Incident,
    snapshot: ScheduleSnapshot,
    *,
    allow_substitutes: bool = False,
) -> PreparedRecovery:
    """Recovery context and planning snapshot for an incident.

    A supply event that cannot be applied to the supply snapshot is the
    caller's data problem, so it is reported as 422 rather than hidden.
    """
    try:
        return prepare_for_incident(incident, snapshot, allow_substitutes=allow_substitutes)
    except (ShortageEventError, RecoveryInputError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


# ---------------------------------------------------------------------------
# POST /api/v1/schedule-snapshots — import schedule snapshot
# ---------------------------------------------------------------------------


@router.post(
    "/api/v1/schedule-snapshots",
    response_model=ScheduleSnapshot,
    status_code=status.HTTP_201_CREATED,
    summary="导入排程快照",
    description="接收来自 APS 系统的排程快照数据，存储为不可变的 ScheduleSnapshot。",
)
async def create_schedule_snapshot(
    body: ScheduleSnapshot,
    current_user: CurrentUser = Depends(get_optional_current_user),
) -> ScheduleSnapshot:
    body = await assign_snapshot_version(body)
    body.created_by = body.created_by or current_user.user_id
    key = str(body.snapshot_id)
    _snapshot_store[key] = body
    await persist_schedule_snapshot(body, user_id=current_user.user_id)
    logger.info("Schedule snapshot stored: %s", key)
    return body


# ---------------------------------------------------------------------------
# GET /api/v1/incidents/{incident_id}/impact-report
# ---------------------------------------------------------------------------


@router.get(
    "/api/v1/incidents/{incident_id}/impact-report",
    response_model=ImpactReport,
    summary="查询影响报告",
    description="根据 incident_id 查询影响范围分析报告。首次请求时执行分析并缓存结果。",
    responses={404: {"description": "Incident 或 ScheduleSnapshot 不存在"}},
)
async def get_impact_report(incident_id: UUID) -> ImpactReport:
    # Return cached report if available
    cache_key = str(incident_id)
    if cache_key in _impact_report_cache:
        return _impact_report_cache[cache_key]

    persisted_report = await fetch_impact_report(incident_id)
    if persisted_report is not None:
        _impact_report_cache[cache_key] = persisted_report
        return persisted_report

    # Look up incident from the incidents API in-memory store
    from app.api.incidents import _incident_store

    incident = _incident_store.get(cache_key)
    if incident is None:
        incident = await fetch_incident(incident_id)
        if incident is not None:
            _incident_store[cache_key] = incident
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found",
        )

    snapshot = await snapshot_for_incident(incident)

    try:
        report = await analyze_incident_impact(incident, snapshot)
    except (ShortageEventError, RecoveryInputError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    _impact_report_cache[cache_key] = report
    await persist_impact_report(report)
    return report


# ---------------------------------------------------------------------------
# GET /api/v1/incidents/{incident_id}/strategy
# ---------------------------------------------------------------------------


@router.get(
    "/api/v1/incidents/{incident_id}/strategy",
    response_model=StrategyRecommendation,
    summary="查询策略推荐",
    description=("根据 incident_id 查询高层策略推荐。需要先有影响报告（自动触发分析）。"),
    responses={404: {"description": "Incident 不存在或影响报告尚未生成"}},
)
async def get_strategy(
    incident_id: UUID,
    estimated_repair_time_minutes: float | None = Query(
        None, description="设备预计修复时间（分钟）。不传时取异常自带的预计时长，都没有则按 60"
    ),
) -> StrategyRecommendation:
    cache_key = str(incident_id)

    # Return cached strategy if available
    if cache_key in _strategy_cache:
        return _strategy_cache[cache_key]

    persisted_strategy = await fetch_strategy_recommendation(incident_id)
    if persisted_strategy is not None:
        _strategy_cache[cache_key] = persisted_strategy
        return persisted_strategy

    # Ensure impact report exists (trigger analysis if needed)
    if cache_key not in _impact_report_cache:
        # Try to generate it
        report = await get_impact_report(incident_id)
    else:
        report = _impact_report_cache[cache_key]

    from app.api.incidents import _incident_store

    incident = _incident_store.get(cache_key)
    if estimated_repair_time_minutes is None:
        estimated_repair_time_minutes = (
            expected_wait_minutes(incident, report)
            if incident is not None
            else DEFAULT_WAIT_MINUTES
        )

    snapshot = await snapshot_for_incident(incident) if incident else await current_snapshot()
    total_active_work_orders = len(snapshot.work_orders) if snapshot else 0

    # Use empty similar_cases and default PreferenceProfile for MVP
    similar_cases: list = []
    preference_profile = PreferenceProfile(
        planner_id="default",
        strategy_preferences={},
        adjustment_patterns=[],
        override_history=[],
        updated_at=datetime.now(tz=UTC),
    )

    selector = StrategySelector()
    recommendation = await selector.select_strategy(
        impact_report=report,
        similar_cases=similar_cases,
        preference_profile=preference_profile,
        total_active_work_orders=total_active_work_orders,
        estimated_repair_time_minutes=estimated_repair_time_minutes,
    )

    _strategy_cache[cache_key] = recommendation
    await persist_strategy_recommendation(incident_id, recommendation)
    return recommendation
