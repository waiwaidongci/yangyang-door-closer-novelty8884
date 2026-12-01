"""Integration tests for the sampling-inspection workflow.

These tests need PostgreSQL (SAMPLING_TEST_DATABASE_URL or DATABASE_URL).
The Redis client is replaced by a small in-process stub, so the suite has a
single external dependency.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0123")
if os.environ.get("SAMPLING_TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["SAMPLING_TEST_DATABASE_URL"]
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")

import src.cache as cache  # noqa: E402


class RedisStub:
    """Covers the quota counter and the worker wake-up hint.

    Quota windows are a production concern; the stub always allows writes so
    the workflow tests are not coupled to wall-clock buckets.
    """

    def eval(self, _script, _numkeys, _key, _window):
        return 1

    def pipeline(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def lpush(self, *_):
        return self

    def ltrim(self, *_):
        return self

    def execute(self):
        return []

    def blpop(self, *_args, **_kwargs):
        return None

    def ping(self):
        return True

    def close(self):
        return None


cache.client = RedisStub()

from fastapi.testclient import TestClient  # noqa: E402

from src.app import app  # noqa: E402
from src.database import pool  # noqa: E402
from src.domain import sampling as domain  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402
from src.models import users  # noqa: E402
from src.security import issue_token, password_digest  # noqa: E402
from src.services.compute import process_one  # noqa: E402


def _database_ready():
    if not os.environ.get("DATABASE_URL"):
        return False
    try:
        import psycopg

        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _database_ready(), reason="PostgreSQL is not available")

ROLES = {
    "analyst": "analyst",
    "reviewer": "reviewer",
    "reader": "reader",
    "inspector": "inspector",
    "inspector2": "inspector",
}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="module")
def principals(client):
    with pool.connection() as conn:
        conn.execute(
            "TRUNCATE urgent_reports, receipts, inspection_tasks, sampling_plans, "
            "reviews, runs, datasets, audit_events, users CASCADE"
        )
        for name, role in ROLES.items():
            users.insert(conn, name, role, password_digest("Local-door-2026!"))
        rows = conn.execute("SELECT id, username FROM users").fetchall()
    return {row["username"]: {"Authorization": f"Bearer {issue_token(str(row['id']))}"} for row in rows}


@pytest.fixture()
def approved_run(client, principals):
    """A fresh approved run; the queue is drained synchronously."""
    name = f"pytest-batch-{uuid4().hex[:8]}.json"
    response = client.post("/api/closer-bench", headers=principals["analyst"],
                           json={"name": name, "rows": sample_rows()})
    assert response.status_code == 201, response.text
    dataset_id = response.json()["id"]
    response = client.post("/api/runs", json={"dataset_id": dataset_id},
                           headers={**principals["analyst"], "Idempotency-Key": uuid4().hex})
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    while process_one():
        pass
    response = client.put(f"/api/runs/{run_id}/review", headers=principals["reviewer"],
                          json={"verdict": "approve", "note": "边界质量达标，批准交接。"})
    assert response.status_code == 200, response.text
    return run_id


@pytest.fixture()
def plan(client, principals, approved_run):
    response = client.post(f"/api/runs/{approved_run}/sampling-plan", headers=principals["analyst"],
                           json={"strata_count": 3, "per_stratum": 2, "slots_per_shift": 3, "seed": 42})
    assert response.status_code == 201, response.text
    return approved_run, response.json()


def _board(client, headers, run_id):
    response = client.get(f"/api/runs/{run_id}/sampling-plan/tasks", headers=headers,
                          params={"limit": 100})
    assert response.status_code == 200, response.text
    return response.json()


def _claim(client, headers, task_id):
    return client.post(f"/api/sampling-tasks/{task_id}/claim", headers=headers)


def _receipt(client, headers, task_id, result, note=None):
    payload = {"result": result}
    if note is not None:
        payload["note"] = note
    return client.post(f"/api/sampling-tasks/{task_id}/receipt", headers=headers, json=payload)


def _finish_shift_work(client, headers, run_id, results):
    """Claim and receipt every sampled task in board order; results maps item_id to outcome."""
    for task in _board(client, headers, run_id)["items"]:
        if task["kind"] != "sampled":
            continue
        assert _claim(client, headers, task["id"]).status_code == 200
        response = _receipt(client, headers, task["id"], results[task["item_id"]])
        assert response.status_code == 200, response.text


def test_plan_requires_approval(client, principals):
    name = f"pytest-pending-{uuid4().hex[:8]}.json"
    response = client.post("/api/closer-bench", headers=principals["analyst"],
                           json={"name": name, "rows": sample_rows()})
    dataset_id = response.json()["id"]
    response = client.post("/api/runs", json={"dataset_id": dataset_id},
                           headers={**principals["analyst"], "Idempotency-Key": uuid4().hex})
    run_id = response.json()["id"]
    while process_one():
        pass
    response = client.post(f"/api/runs/{run_id}/sampling-plan", headers=principals["analyst"], json={})
    assert response.status_code == 409
    assert response.json()["code"] == "plan_requires_approval"


def test_plan_creation_stratifies_passers(client, principals, plan):
    run_id, detail = plan
    design = detail["design"]
    assert design["seed"] == 42
    assert sum(tier["size"] for tier in design["strata"]) == design["population"]
    assert len(detail["items"]) == design["sample_size"]
    for tier in design["strata"]:
        picked = [item for item in detail["items"] if item["stratum"] == tier["stratum"]]
        assert len(picked) == tier["sample_size"]
        for item in picked:
            assert item["inclusion_prob"] == pytest.approx(tier["sample_size"] / tier["size"])
            assert item["weight"] == pytest.approx(tier["size"] / tier["sample_size"], abs=1e-4)
    # The draw reproduces from the stored seed and the run's records (回读能查抽验依据).
    run = client.get(f"/api/runs/{run_id}", headers=principals["analyst"]).json()
    frame = domain.passed_frame(run["report"]["artifact"]["records"])
    assert domain.frame_digest(frame) == design["frame_sha256"]
    _, sample = domain.draw(frame, 3, 2, 42)
    assert sorted(row["item_id"] for row in sample) == sorted(item["item_id"] for item in detail["items"])


def test_plan_is_idempotent_per_run(client, principals, plan):
    run_id, detail = plan
    again = client.post(f"/api/runs/{run_id}/sampling-plan", headers=principals["analyst"],
                        json={"strata_count": 3, "per_stratum": 2, "slots_per_shift": 3, "seed": 42})
    assert again.status_code == 201
    assert again.json()["plan_id"] == detail["plan_id"]


def test_plan_forbidden_for_inspector(client, principals, approved_run):
    response = client.post(f"/api/runs/{approved_run}/sampling-plan", headers=principals["inspector"], json={})
    assert response.status_code == 403


def test_estimate_waits_for_complete_receipts(client, principals, plan):
    run_id, detail = plan
    pending = client.get(f"/api/runs/{run_id}/sampling-plan/estimate", headers=principals["reader"])
    assert pending.status_code == 409
    assert pending.json()["code"] == "receipts_incomplete"
    results = {item["item_id"]: ("defect" if index % 3 == 0 else "pass")
               for index, item in enumerate(detail["items"])}
    _finish_shift_work(client, principals["inspector"], run_id, results)
    done = client.get(f"/api/runs/{run_id}/sampling-plan/estimate", headers=principals["reader"])
    assert done.status_code == 200, done.text
    report = done.json()
    outcomes = [(item["stratum"], 1 if results[item["item_id"]] == "defect" else 0)
                for item in detail["items"]]
    expected = domain.estimate(detail["design"]["strata"], outcomes)
    assert report["miss_rate"] == expected["miss_rate"]
    assert report["estimated_misses"] == expected["estimated_misses"]
    assert report["standard_error"] == expected["standard_error"]


def test_urgent_report_converts_sampled_item_and_shares_receipt(client, principals, plan):
    run_id, detail = plan
    item = detail["items"][0]
    response = client.post(f"/api/runs/{run_id}/sampling-plan/urgent-reports",
                           headers=principals["inspector"],
                           json={"item_id": item["item_id"], "workstation": "工位A3"})
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["converted_sampled_item"] is True
    board = _board(client, principals["analyst"], run_id)
    assert board["total"] == len(detail["items"])  # 做一次复验：不新建任务
    task = next(row for row in board["items"] if row["item_id"] == item["item_id"])
    assert task["urgent"] is True and task["kind"] == "sampled"
    assert _claim(client, principals["inspector"], task["id"]).status_code == 200
    receipt = _receipt(client, principals["inspector"], task["id"], "defect")
    assert receipt.status_code == 200
    assert receipt.json()["shared_with_reports"] == 1  # 两边共用回单
    reports = client.get(f"/api/runs/{run_id}/sampling-plan/urgent-reports",
                         headers=principals["analyst"]).json()
    assert reports[0]["receipt_id"] == receipt.json()["id"]


def test_urgent_only_item_is_excluded_from_estimate(client, principals, plan):
    run_id, detail = plan
    run = client.get(f"/api/runs/{run_id}", headers=principals["analyst"]).json()
    sampled = {item["item_id"] for item in detail["items"]}
    passer = next(record["id"] for record in run["report"]["artifact"]["records"]
                  if not record["review"] and record["id"] not in sampled)
    response = client.post(f"/api/runs/{run_id}/sampling-plan/urgent-reports",
                           headers=principals["inspector"],
                           json={"item_id": passer, "workstation": "工位B1"})
    assert response.status_code == 201
    assert response.json()["converted_sampled_item"] is False
    board = _board(client, principals["analyst"], run_id)
    urgent_task = next(row for row in board["items"] if row["item_id"] == passer)
    assert urgent_task["kind"] == "urgent"
    assert _claim(client, principals["inspector"], urgent_task["id"]).status_code == 200
    assert _receipt(client, principals["inspector"], urgent_task["id"], "defect").status_code == 200
    results = {item["item_id"]: "pass" for item in detail["items"]}
    _finish_shift_work(client, principals["inspector"], run_id, results)
    report = client.get(f"/api/runs/{run_id}/sampling-plan/estimate", headers=principals["reader"]).json()
    assert report["estimated_misses"] == 0  # 未抽中的急验件不计入估计
    assert report["miss_rate"] == 0


def test_urgent_report_displaces_unstarted_sampled_across_shifts(client, principals, approved_run):
    response = client.post(f"/api/runs/{approved_run}/sampling-plan", headers=principals["analyst"],
                           json={"strata_count": 3, "per_stratum": 2, "slots_per_shift": 1, "seed": 5})
    assert response.status_code == 201, response.text
    detail = response.json()
    weights_before = {item["item_id"]: item["weight"] for item in detail["items"]}
    run = client.get(f"/api/runs/{approved_run}", headers=principals["analyst"]).json()
    sampled = set(weights_before)
    passer = next(record["id"] for record in run["report"]["artifact"]["records"]
                  if not record["review"] and record["id"] not in sampled)
    response = client.post(f"/api/runs/{approved_run}/sampling-plan/urgent-reports",
                           headers=principals["inspector"],
                           json={"item_id": passer, "workstation": "工位C2"})
    assert response.status_code == 201
    board = _board(client, principals["analyst"], approved_run)
    urgent = next(row for row in board["items"] if row["item_id"] == passer)
    assert urgent["shift_no"] == 1  # 优先急验
    deferred = [row for row in board["items"] if row["deferred_from"] is not None]
    assert deferred and all(row["kind"] == "sampled" for row in deferred)  # 跨班补测
    after = client.get(f"/api/runs/{approved_run}/sampling-plan", headers=principals["analyst"]).json()
    assert {item["item_id"]: item["weight"] for item in after["items"]} == weights_before  # 名单权重不变


def test_claim_conflict_and_retry_keep_first_slot(client, principals, plan):
    run_id, detail = plan
    task_id = detail["items"][0]["task_id"]
    first = _claim(client, principals["inspector"], task_id)
    assert first.status_code == 200
    slot = first.json()["slot_no"]
    retry = _claim(client, principals["inspector"], task_id)
    assert retry.status_code == 200 and retry.json()["slot_no"] == slot  # 重试不重复占用台架
    other = _claim(client, principals["inspector2"], task_id)
    assert other.status_code == 409 and other.json()["code"] == "task_claimed"  # 沿用先确认的台架位


def test_concurrent_claims_confirm_a_single_slot(client, principals, plan):
    run_id, detail = plan
    task_id = detail["items"][0]["task_id"]
    actors = [principals["inspector"], principals["inspector2"]] * 3
    with ThreadPoolExecutor(max_workers=6) as pool_exec:
        responses = list(pool_exec.map(lambda headers: _claim(client, headers, task_id), actors))
    ok = [response for response in responses if response.status_code == 200]
    conflicts = [response for response in responses if response.status_code == 409]
    assert len(conflicts) == 3  # the second post always loses
    assert {response.json()["slot_no"] for response in ok} == {ok[0].json()["slot_no"]}
    board = _board(client, principals["analyst"], run_id)
    task = next(row for row in board["items"] if row["id"] == task_id)
    assert task["state"] == "claimed" and task["slot_no"] == ok[0].json()["slot_no"]


def test_claim_rejects_future_shift(client, principals, plan):
    run_id, detail = plan
    board = _board(client, principals["analyst"], run_id)
    future = next(row for row in board["items"] if row["shift_no"] > board["current_shift"])
    response = _claim(client, principals["inspector"], future["id"])
    assert response.status_code == 409
    assert response.json()["code"] == "task_not_current"


def test_receipt_rules(client, principals, plan):
    run_id, detail = plan
    task_id = detail["items"][0]["task_id"]
    assert _receipt(client, principals["inspector"], task_id, "pass").status_code == 409
    assert _claim(client, principals["inspector"], task_id).status_code == 200
    wrong_post = _receipt(client, principals["inspector2"], task_id, "pass")
    assert wrong_post.status_code == 409 and wrong_post.json()["code"] == "task_owned_by_other"
    receipt = _receipt(client, principals["inspector"], task_id, "defect", note="弹簧疲劳")
    assert receipt.status_code == 200
    replay = _receipt(client, principals["inspector"], task_id, "defect", note="弹簧疲劳")
    assert replay.status_code == 200 and replay.json()["id"] == receipt.json()["id"]
    conflict = _receipt(client, principals["inspector"], task_id, "pass")
    assert conflict.status_code == 409 and conflict.json()["code"] == "receipt_finalized"


def test_urgent_report_on_receipted_item_shares_existing_receipt(client, principals, plan):
    run_id, detail = plan
    item = detail["items"][0]
    assert _claim(client, principals["inspector"], item["task_id"]).status_code == 200
    receipt = _receipt(client, principals["inspector"], item["task_id"], "pass")
    assert receipt.status_code == 200
    report = client.post(f"/api/runs/{run_id}/sampling-plan/urgent-reports",
                         headers=principals["inspector"],
                         json={"item_id": item["item_id"], "workstation": "工位E5"})
    assert report.status_code == 201
    assert report.json()["receipt_id"] == receipt.json()["id"]


def test_urgent_report_unknown_item(client, principals, plan):
    run_id, _ = plan
    response = client.post(f"/api/runs/{run_id}/sampling-plan/urgent-reports",
                           headers=principals["inspector"],
                           json={"item_id": "door-close-999", "workstation": "工位C"})
    assert response.status_code == 404
    assert response.json()["code"] == "item_not_in_batch"


def test_readback_exposes_sampling_basis(client, principals, plan):
    run_id, detail = plan
    response = client.get(f"/api/runs/{run_id}/sampling-plan", headers=principals["reader"])
    assert response.status_code == 200
    design = response.json()["design"]
    assert design["algorithm"] == domain.ALGORITHM
    assert design["seed"] == 42
    assert len(design["frame_sha256"]) == 64
    assert response.json()["progress"]["sampled"] == len(detail["items"])
