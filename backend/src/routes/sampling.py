from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.sampling import PlanInput, ReceiptInput, UrgentInput
from src.services import sampling


router = APIRouter(tags=["Sampling inspection"])


@router.post("/runs/{run_id}/sampling-plan", status_code=201)
def create_plan(run_id: UUID, data: PlanInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"sampling-plan:{user['id']}", 12):
        raise Problem(429, "sampling_limited", "Sampling quota reached.")
    return sampling.create_plan(run_id, data, user["id"])


@router.get("/runs/{run_id}/sampling-plan")
def plan_detail(run_id: UUID, _user=Depends(current_user)):
    """Read back the sampling basis: strata, seed, inclusion probabilities."""
    return sampling.plan_detail(run_id)


@router.get("/runs/{run_id}/sampling-plan/estimate")
def estimate(run_id: UUID, _user=Depends(current_user)):
    """Inclusion-probability-weighted miss rate, reported once every sampled receipt is in."""
    return sampling.miss_rate(run_id)


@router.get("/runs/{run_id}/sampling-plan/tasks")
def board(
    run_id: UUID,
    shift_no: Annotated[int | None, Query(ge=1)] = None,
    state: Literal["pending", "claimed", "receipted"] | None = None,
    kind: Literal["sampled", "urgent"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return sampling.board(run_id, shift_no, state, kind, limit, offset)


@router.post("/runs/{run_id}/sampling-plan/urgent-reports", status_code=201)
def report_urgent(run_id: UUID, data: UrgentInput, user=Depends(require(Role.INSPECTOR))):
    if not write_allowed(f"urgent:{user['id']}", 30):
        raise Problem(429, "sampling_limited", "Sampling quota reached.")
    return sampling.report_urgent(run_id, data, user["id"])


@router.get("/runs/{run_id}/sampling-plan/urgent-reports")
def list_reports(run_id: UUID, _user=Depends(current_user)):
    return sampling.list_reports(run_id)


@router.post("/sampling-tasks/{task_id}/claim")
def claim(task_id: UUID, user=Depends(require(Role.INSPECTOR))):
    if not write_allowed(f"claim:{user['id']}", 30):
        raise Problem(429, "sampling_limited", "Sampling quota reached.")
    return sampling.claim(task_id, user["id"])


@router.post("/sampling-tasks/{task_id}/receipt")
def receipt(task_id: UUID, data: ReceiptInput, user=Depends(require(Role.INSPECTOR))):
    if not write_allowed(f"receipt:{user['id']}", 30):
        raise Problem(429, "sampling_limited", "Sampling quota reached.")
    return sampling.submit_receipt(task_id, data, user["id"])
