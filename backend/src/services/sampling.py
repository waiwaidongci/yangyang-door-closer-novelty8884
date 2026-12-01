import secrets

from src.database import pool
from src.domain import sampling as draw
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, reviews, runs
from src.models import sampling as db


def _plan_or_404(conn, run_id, lock=False):
    plan = db.plan_by_run(conn, run_id, lock=lock)
    if plan is None:
        raise Problem(404, "plan_missing", "The run has no sampling plan.")
    return plan


def _cascade(conn, plan, shift_no, trigger_id):
    """Keep every shift within bench capacity. Unstarted routine sampled tasks
    move across shifts (跨班补测) without touching the sample list or weights;
    work already started and earlier urgent tasks are never preempted, so an
    incoming urgent task sinks a shift only when nothing may be displaced."""
    capacity = plan["slots_per_shift"]
    trigger_shift = shift_no
    queue = [shift_no]
    while queue:
        current = queue.pop(0)
        overflow = db.shift_load(conn, plan["id"], current) - capacity
        if overflow <= 0:
            continue
        movable = db.displaceable(conn, plan["id"], current)
        moved = 0
        for task in movable[:overflow]:
            db.move_task(conn, task["id"], current + 1, current)
            moved += 1
        if moved:
            queue.append(current + 1)
        if overflow - moved > 0 and trigger_shift == current:
            db.move_task(conn, trigger_id, current + 1, None)
            trigger_shift = current + 1
            queue.append(current + 1)


def create_plan(run_id, data, actor_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        existing = db.plan_by_run(conn, run_id)
        if existing is not None:
            return _detail(conn, existing)
        review = reviews.retrieve(conn, run_id)
        if review is None or review["verdict"] != Verdict.APPROVE:
            raise Problem(409, "plan_requires_approval", "Sampling requires an approved run.")
        frame = draw.passed_frame(run["report"]["artifact"]["records"])
        if len(frame) < data.strata_count:
            raise Problem(422, "insufficient_passed", "Not enough initial-screen passers to stratify.")
        seed = data.seed if data.seed is not None else secrets.randbelow(2**63)
        strata, sample = draw.draw(frame, data.strata_count, data.per_stratum, seed)
        basis = {"algorithm": draw.ALGORITHM, "seed": seed, "strata": strata}
        plan, created = db.create_plan(
            conn, run_id, data, seed, len(frame), len(sample), draw.frame_digest(frame), basis, actor_id,
        )
        if not created:
            return _detail(conn, db.plan_by_run(conn, run_id))
        for position, item in enumerate(sample):
            db.insert_task(conn, plan["id"], item, "sampled", False, 1 + position // data.slots_per_shift)
        audit.record(conn, actor_id, "sampling.plan_created", plan["id"], {
            "run_id": str(run_id), "population": len(frame), "sample_size": len(sample), "seed": seed,
        })
        return _detail(conn, db.plan_by_run(conn, run_id))


def _item_view(task, receipt):
    return {
        "task_id": task["id"],
        "item_id": task["item_id"],
        "stratum": task["stratum"],
        "inclusion_prob": task["inclusion_prob"],
        "weight": task["weight"],
        "urgent": task["urgent"],
        "state": task["state"],
        "shift_no": task["shift_no"],
        "slot_no": task["slot_no"],
        "deferred_from": task["deferred_from"],
        "receipt": {"result": receipt["result"], "created_at": receipt["created_at"]} if receipt else None,
    }


def _detail(conn, plan):
    tasks = db.tasks_for_plan(conn, plan["id"], kind="sampled")
    receipts = {row["task_id"]: row for row in db.receipts_for_plan(conn, plan["id"])}
    receipted = sum(1 for task in tasks if task["state"] == "receipted")
    return {
        "plan_id": plan["id"],
        "run_id": plan["run_id"],
        "state": "complete" if receipted == len(tasks) else "open",
        "created_at": plan["created_at"],
        "design": {
            "algorithm": plan["basis"]["algorithm"],
            "seed": plan["seed"],
            "strata_count": plan["strata_count"],
            "per_stratum": plan["per_stratum"],
            "population": plan["population"],
            "sample_size": plan["sample_size"],
            "frame_sha256": plan["frame_sha256"],
            "strata": plan["basis"]["strata"],
        },
        "slots_per_shift": plan["slots_per_shift"],
        "current_shift": db.current_shift(conn, plan["id"]),
        "progress": {
            "sampled": len(tasks),
            "receipted": receipted,
            "claimed": sum(1 for task in tasks if task["state"] == "claimed"),
            "pending": sum(1 for task in tasks if task["state"] == "pending"),
            "deferred": sum(1 for task in tasks if task["deferred_from"] is not None),
        },
        "items": [_item_view(task, receipts.get(task["id"])) for task in tasks],
        "urgent_reports": db.reports_for_plan(conn, plan["id"]),
    }


def plan_detail(run_id):
    with pool.connection() as conn:
        return _detail(conn, _plan_or_404(conn, run_id))


def board(run_id, shift_no, state, kind, limit, offset):
    with pool.connection() as conn:
        plan = _plan_or_404(conn, run_id)
        total, page = db.board_page(conn, plan["id"], shift_no, state, kind, limit, offset)
        return {
            "plan_id": plan["id"],
            "run_id": plan["run_id"],
            "current_shift": db.current_shift(conn, plan["id"]),
            "total": total,
            "offset": offset,
            "items": page,
        }


def report_urgent(run_id, data, actor_id):
    with pool.connection() as conn:
        plan = _plan_or_404(conn, run_id, lock=True)
        run = runs.retrieve(conn, run_id)
        batch = {record["id"] for record in run["report"]["artifact"]["records"]}
        if data.item_id not in batch:
            raise Problem(404, "item_not_in_batch", "The closer is not part of this approved batch.")
        existing = db.report_by_item(conn, plan["id"], data.item_id)
        if existing is not None:
            return existing
        task = db.task_by_item(conn, plan["id"], data.item_id)
        converted = task is not None and not task["urgent"]
        receipt_id = None
        if task is None:
            task = db.insert_task(conn, plan["id"], {"item_id": data.item_id}, "urgent", True,
                                  db.current_shift(conn, plan["id"]))
            _cascade(conn, plan, task["shift_no"], task["id"])
            task = db.task_by_id(conn, task["id"])
        else:
            db.mark_urgent(conn, task["id"])
            if task["state"] == "receipted":
                receipt_id = db.receipt_for_task(conn, task["id"])["id"]
            elif task["state"] == "pending":
                current = db.current_shift(conn, plan["id"])
                if task["shift_no"] > current:
                    db.move_task(conn, task["id"], current, None)
                _cascade(conn, plan, current, task["id"])
        report = db.insert_report(
            conn, plan["id"], task["id"], data.item_id, data.workstation, data.note, receipt_id, actor_id,
        )
        audit.record(conn, actor_id, "sampling.urgent_reported", plan["id"], {
            "item_id": data.item_id, "workstation": data.workstation,
            "task_id": str(task["id"]), "converted_sampled_item": converted,
        })
        return {**report, "converted_sampled_item": converted}


def list_reports(run_id):
    with pool.connection() as conn:
        plan = _plan_or_404(conn, run_id)
        return db.reports_for_plan(conn, plan["id"])


def claim(task_id, actor_id):
    with pool.connection() as conn:
        task = db.task_by_id(conn, task_id)
        if task is None:
            raise Problem(404, "task_missing", "Inspection task was not found.")
        plan = db.plan_by_id(conn, task["plan_id"], lock=True)
        task = db.task_by_id(conn, task_id, lock=True)
        if task["state"] == "receipted":
            raise Problem(409, "task_closed", "The receipt for this task is already in.")
        if task["state"] == "claimed":
            if str(task["claimed_by"]) == str(actor_id):
                return task  # Retry keeps the first-confirmed bench slot.
            raise Problem(409, "task_claimed", "Another post already confirmed a bench slot for this task.")
        current = db.current_shift(conn, plan["id"])
        if task["shift_no"] != current:
            raise Problem(409, "task_not_current", "This task is scheduled for a later shift.")
        free = sorted(set(range(1, plan["slots_per_shift"] + 1)) - db.used_slots(conn, plan["id"], current))
        if not free:
            raise Problem(409, "shift_full", "No bench slot is free in the current shift.")
        claimed = db.claim_task(conn, task_id, free[0], actor_id)
        audit.record(conn, actor_id, "sampling.task_claimed", plan["id"], {
            "task_id": str(task_id), "item_id": claimed["item_id"],
            "shift_no": claimed["shift_no"], "slot_no": claimed["slot_no"],
        })
        return claimed


def submit_receipt(task_id, data, actor_id):
    with pool.connection() as conn:
        task = db.task_by_id(conn, task_id)
        if task is None:
            raise Problem(404, "task_missing", "Inspection task was not found.")
        plan = db.plan_by_id(conn, task["plan_id"], lock=True)
        task = db.task_by_id(conn, task_id, lock=True)
        existing = db.receipt_for_task(conn, task_id)
        if existing is not None:
            if (existing["result"] == data.result and existing["note"] == data.note
                    and str(existing["submitted_by"]) == str(actor_id)):
                return {**existing, "shared_with_reports": _shared(conn, task_id)}
            raise Problem(409, "receipt_finalized", "This task already has a receipt.")
        if task["state"] == "pending":
            raise Problem(409, "task_not_claimed", "Claim a bench slot before submitting the receipt.")
        if str(task["claimed_by"]) != str(actor_id):
            raise Problem(409, "task_owned_by_other", "Only the claiming post can submit this receipt.")
        receipt = db.insert_receipt(conn, task, data.result.value, data.note, actor_id)
        db.close_task(conn, task_id)
        shared = db.share_receipt(conn, task_id, receipt["id"])
        audit.record(conn, actor_id, "sampling.receipt_submitted", plan["id"], {
            "task_id": str(task_id), "item_id": task["item_id"],
            "result": data.result.value, "shared_with_reports": len(shared),
        })
        if task["kind"] == "sampled" and db.sampled_outstanding(conn, plan["id"]) == 0:
            audit.record(conn, actor_id, "sampling.plan_completed", plan["id"],
                         {"sample_size": plan["sample_size"]})
        return {**receipt, "shared_with_reports": len(shared)}


def _shared(conn, task_id):
    return conn.execute(
        "SELECT count(*) AS n FROM urgent_reports WHERE task_id=%s AND receipt_id IS NOT NULL", (task_id,),
    ).fetchone()["n"]


def miss_rate(run_id):
    with pool.connection() as conn:
        plan = _plan_or_404(conn, run_id)
        sampled = db.tasks_for_plan(conn, plan["id"], kind="sampled")
        receipts = {row["task_id"]: row for row in db.receipts_for_plan(conn, plan["id"])}
        outstanding = [task["item_id"] for task in sampled if task["id"] not in receipts]
        if outstanding:
            raise Problem(409, "receipts_incomplete",
                          f"{len(outstanding)} of {len(sampled)} sampled receipts are still out.")
        results = [
            (task["stratum"], 1 if receipts[task["id"]]["result"] == "defect" else 0)
            for task in sampled
        ]
        estimate = draw.estimate(plan["basis"]["strata"], results)
        return {
            "plan_id": plan["id"],
            "run_id": plan["run_id"],
            "frame_sha256": plan["frame_sha256"],
            **estimate,
        }
