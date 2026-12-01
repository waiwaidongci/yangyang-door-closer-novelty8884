from uuid import uuid4

from psycopg.types.json import Jsonb


PLAN_SUMMARY = "id, run_id, strata_count, per_stratum, slots_per_shift, seed, population, sample_size, frame_sha256, created_at"


def create_plan(conn, run_id, data, seed, population, sample_size, digest, basis, actor_id):
    created = conn.execute(
        f"""INSERT INTO sampling_plans(id,run_id,created_by,strata_count,per_stratum,slots_per_shift,seed,population,sample_size,frame_sha256,basis)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(run_id) DO NOTHING RETURNING {PLAN_SUMMARY}""",
        (uuid4(), run_id, actor_id, data.strata_count, data.per_stratum, data.slots_per_shift,
         seed, population, sample_size, digest, Jsonb(basis)),
    ).fetchone()
    if created:
        return created, True
    return plan_by_run(conn, run_id), False


def plan_by_run(conn, run_id, lock=False):
    statement = "SELECT * FROM sampling_plans WHERE run_id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (run_id,)).fetchone()


def plan_by_id(conn, plan_id, lock=False):
    statement = "SELECT * FROM sampling_plans WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (plan_id,)).fetchone()


def insert_task(conn, plan_id, item, kind, urgent, shift_no):
    return conn.execute(
        """INSERT INTO inspection_tasks(id,plan_id,item_id,kind,urgent,stratum,inclusion_prob,weight,shift_no)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), plan_id, item["item_id"], kind, urgent,
         item.get("stratum"), item.get("inclusion_prob"), item.get("weight"), shift_no),
    ).fetchone()


def task_by_id(conn, task_id, lock=False):
    statement = "SELECT * FROM inspection_tasks WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (task_id,)).fetchone()


def task_by_item(conn, plan_id, item_id):
    return conn.execute(
        "SELECT * FROM inspection_tasks WHERE plan_id=%s AND item_id=%s", (plan_id, item_id),
    ).fetchone()


def tasks_for_plan(conn, plan_id, kind=None):
    if kind is None:
        return conn.execute(
            "SELECT * FROM inspection_tasks WHERE plan_id=%s ORDER BY shift_no, created_at, id", (plan_id,),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM inspection_tasks WHERE plan_id=%s AND kind=%s ORDER BY shift_no, created_at, id",
        (plan_id, kind),
    ).fetchall()


def board_page(conn, plan_id, shift_no, state, kind, limit, offset):
    clauses, args = ["plan_id=%s"], [plan_id]
    if shift_no is not None:
        clauses.append("shift_no=%s")
        args.append(shift_no)
    if state is not None:
        clauses.append("state=%s")
        args.append(state)
    if kind is not None:
        clauses.append("kind=%s")
        args.append(kind)
    where = " AND ".join(clauses)
    total = conn.execute(f"SELECT count(*) AS n FROM inspection_tasks WHERE {where}", args).fetchone()["n"]
    page = conn.execute(
        f"SELECT * FROM inspection_tasks WHERE {where} ORDER BY shift_no, created_at, id LIMIT %s OFFSET %s",
        (*args, limit, offset),
    ).fetchall()
    return total, page


def current_shift(conn, plan_id):
    """Earliest shift with unfinished work; the latest shift once all work is done."""
    row = conn.execute(
        """SELECT
            (SELECT MIN(shift_no) FROM inspection_tasks WHERE plan_id=%s AND state<>'receipted') AS open_shift,
            (SELECT MAX(shift_no) FROM inspection_tasks WHERE plan_id=%s) AS last_shift""",
        (plan_id, plan_id),
    ).fetchone()
    return row["open_shift"] or row["last_shift"] or 1


def shift_load(conn, plan_id, shift_no):
    return conn.execute(
        "SELECT count(*) AS n FROM inspection_tasks WHERE plan_id=%s AND shift_no=%s", (plan_id, shift_no),
    ).fetchone()["n"]


def displaceable(conn, plan_id, shift_no):
    """Unstarted routine sampled tasks, routine-queue tail first."""
    return conn.execute(
        """SELECT id FROM inspection_tasks
        WHERE plan_id=%s AND shift_no=%s AND state='pending' AND kind='sampled' AND NOT urgent
        ORDER BY created_at DESC, id DESC""",
        (plan_id, shift_no),
    ).fetchall()


def move_task(conn, task_id, shift_no, deferred_from):
    conn.execute(
        "UPDATE inspection_tasks SET shift_no=%s, deferred_from=%s WHERE id=%s",
        (shift_no, deferred_from, task_id),
    )


def mark_urgent(conn, task_id):
    conn.execute("UPDATE inspection_tasks SET urgent=true WHERE id=%s", (task_id,))


def used_slots(conn, plan_id, shift_no):
    rows = conn.execute(
        "SELECT slot_no FROM inspection_tasks WHERE plan_id=%s AND shift_no=%s AND slot_no IS NOT NULL",
        (plan_id, shift_no),
    ).fetchall()
    return {row["slot_no"] for row in rows}


def claim_task(conn, task_id, slot_no, actor_id):
    return conn.execute(
        """UPDATE inspection_tasks SET state='claimed', slot_no=%s, claimed_by=%s, claimed_at=now()
        WHERE id=%s AND state='pending' RETURNING *""",
        (slot_no, actor_id, task_id),
    ).fetchone()


def close_task(conn, task_id):
    return conn.execute(
        "UPDATE inspection_tasks SET state='receipted' WHERE id=%s AND state='claimed' RETURNING *",
        (task_id,),
    ).fetchone()


def sampled_outstanding(conn, plan_id):
    return conn.execute(
        "SELECT count(*) AS n FROM inspection_tasks WHERE plan_id=%s AND kind='sampled' AND state<>'receipted'",
        (plan_id,),
    ).fetchone()["n"]


def insert_receipt(conn, task, result, note, actor_id):
    return conn.execute(
        """INSERT INTO receipts(id,task_id,plan_id,item_id,result,note,shift_no,submitted_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), task["id"], task["plan_id"], task["item_id"], result, note, task["shift_no"], actor_id),
    ).fetchone()


def receipt_for_task(conn, task_id):
    return conn.execute("SELECT * FROM receipts WHERE task_id=%s", (task_id,)).fetchone()


def receipts_for_plan(conn, plan_id):
    return conn.execute(
        "SELECT * FROM receipts WHERE plan_id=%s ORDER BY created_at, id", (plan_id,),
    ).fetchall()


def share_receipt(conn, task_id, receipt_id):
    """Route one receipt to every urgent report on the task (两边共用回单)."""
    return conn.execute(
        "UPDATE urgent_reports SET receipt_id=%s WHERE task_id=%s AND receipt_id IS NULL RETURNING id",
        (receipt_id, task_id),
    ).fetchall()


def insert_report(conn, plan_id, task_id, item_id, workstation, note, receipt_id, actor_id):
    return conn.execute(
        """INSERT INTO urgent_reports(id,plan_id,task_id,item_id,workstation,note,reported_by,receipt_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(plan_id,item_id) DO NOTHING RETURNING *""",
        (uuid4(), plan_id, task_id, item_id, workstation, note, actor_id, receipt_id),
    ).fetchone()


def report_by_item(conn, plan_id, item_id):
    return conn.execute(
        "SELECT * FROM urgent_reports WHERE plan_id=%s AND item_id=%s", (plan_id, item_id),
    ).fetchone()


def reports_for_plan(conn, plan_id):
    return conn.execute(
        "SELECT * FROM urgent_reports WHERE plan_id=%s ORDER BY created_at, id", (plan_id,),
    ).fetchall()
