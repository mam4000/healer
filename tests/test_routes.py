"""
API route tests using FastAPI's TestClient (no running server or cloud services needed).

All tests run in LOCAL mode: HEALER_SERVER_MODE is not set / set to 'false',
so jobs run synchronously and results are available immediately after the POST.
"""
import os
import asyncio
import base64
import hashlib
import hmac
import json
import time
import pytest

# Force local mode before any healer imports so the routes module sees the
# correct value at import time.
os.environ.setdefault("HEALER_SERVER_MODE", "false")

from fastapi.testclient import TestClient

from healer.web.app import app
import healer.web.routes as routes
from healer.web.models import MoleculeRequest

# ---------------------------------------------------------------------------
# Shared client fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(app) as c:
        yield c


# ---------------------------------------------------------------------------
# Utility / info endpoints (fast, no chemistry)
# ---------------------------------------------------------------------------

def test_health_check(client: TestClient):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"


def test_get_building_blocks(client: TestClient):
    resp = client.get("/api/info/building-blocks")
    assert resp.status_code == 200
    body = resp.json()
    assert "building_blocks" in body
    assert isinstance(body["building_blocks"], list)
    # Must find at least the bundled test SDF
    assert len(body["building_blocks"]) >= 1


def test_get_limits(client: TestClient):
    resp = client.get("/api/info/limits")
    assert resp.status_code == 200
    body = resp.json()
    assert "limits" in body
    assert "server_mode" in body


def test_get_mode(client: TestClient):
    resp = client.get("/api/info/mode")
    assert resp.status_code == 200
    assert "mode" in resp.json()


# ---------------------------------------------------------------------------
# Molecule enumeration — success path
# ---------------------------------------------------------------------------

def test_molecule_enumeration_submit_and_poll(client: TestClient):
    """
    POST a valid molecule and confirm we get a completed job with results.

    Key choices:
    - bb_source='test': uses the bundled 100-BB SDF, always available.
    - reaction_tags=['all']: maximise chance of reactions firing.
    - sim_threshold=0.0: accept all BBs regardless of similarity.
    - max_total_products=5: fast, we just need to confirm the pipeline works.
    - retro_tree_depth=1: single split, fastest path.
    - min_frag_size=3: allow small fragments reachable by the test BB library.
    """
    payload = {
        "molecule": "CC1(C)SC2C(NC(=O)Cc3ccccc3)C(=O)N2C1C(=O)O",  # penicillin
        "bb_source": "test",
        "reaction_tags": ["all"],
        "sim_threshold": 0.0,
        "max_bbs_per_frag": 10,
        "retro_tree_depth": 1,
        "min_frag_size": 3,
        "n_compositions": 5,
        "max_total_products": 5,
    }
    submit_resp = client.post("/api/enumerate/molecule", json=payload)
    assert submit_resp.status_code == 200, submit_resp.text
    submit_body = submit_resp.json()
    assert "job_id" in submit_body
    job_id = submit_body["job_id"]

    # In local mode the job is synchronous — poll immediately
    poll_resp = client.get(f"/api/jobs/{job_id}")
    assert poll_resp.status_code == 200, poll_resp.text
    poll_body = poll_resp.json()

    assert poll_body["status"] == "SUCCESS", (
        f"Job ended with status {poll_body['status']}. "
        f"Check server logs for errors."
    )
    assert poll_body["result"] is not None
    assert "display" in poll_body["result"]
    assert "complete" in poll_body["result"]
    # At minimum the query molecule itself is always returned
    assert len(poll_body["result"]["complete"]) >= 1


# ---------------------------------------------------------------------------
# Molecule enumeration — error handling
# ---------------------------------------------------------------------------

def test_molecule_enumeration_invalid_smiles(client: TestClient):
    """
    Submitting an invalid SMILES string should result in a FAILURE job status,
    not a server crash.
    """
    payload = {
        "molecule": "THIS_IS_NOT_A_SMILES",
        "bb_source": "test",
        "reaction_tags": ["amide coupling"],
        "sim_threshold": 0.0,
        "max_total_products": 1,
    }
    submit_resp = client.post("/api/enumerate/molecule", json=payload)
    assert submit_resp.status_code == 200, submit_resp.text
    job_id = submit_resp.json()["job_id"]

    poll_resp = client.get(f"/api/jobs/{job_id}")
    assert poll_resp.status_code == 200
    assert poll_resp.json()["status"] == "FAILURE"


def test_job_not_found(client: TestClient):
    """Polling a non-existent job ID returns 404."""
    resp = client.get("/api/jobs/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def _chemquery_headers(subject: str) -> dict[str, str]:
    claims = {"sub": subject, "email": f"{subject}@example.test", "tenant_id": "tenant-a", "exp": int(time.time()) + 60}
    payload = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signature = hmac.new(b"test-shared-secret", payload.encode(), hashlib.sha256).hexdigest()
    return {"X-Healer-Caller": payload, "X-Healer-Caller-Signature": signature}


def test_signed_chemquery_context_enforces_job_ownership(client: TestClient, monkeypatch):
    """A job reference cannot be used by a different ChemQuery principal."""
    monkeypatch.setenv("HEALER_AUTH_MODE", "iap")
    monkeypatch.setenv("HEALER_CHEMQUERY_SHARED_SECRET", "test-shared-secret")
    routes._local_jobs["owned-job"] = {
        "status": "SUCCESS",
        "result": {"display": [], "complete": []},
        "error": None,
        "owner": "tenant-a:alice",
    }
    assert client.get("/api/jobs/owned-job", headers=_chemquery_headers("alice")).status_code == 200
    assert client.get("/api/jobs/owned-job", headers=_chemquery_headers("bob")).status_code == 404


# ---------------------------------------------------------------------------
# Site enumeration — success path
# ---------------------------------------------------------------------------

def test_site_enumeration_submit_and_poll(client: TestClient):
    """
    POST a valid site enumeration request and confirm successful completion.
    Very permissive rules so the 100-BB test library passes the property filter.
    """
    payload = {
        "molecule": "CC(=O)Oc1ccccc1C(=O)O",  # aspirin
        "bb_source": "test",
        "reaction_tags": ["all"],
        "rules": {
            "MW":      [0, 1000],
            "HBD":     [0, 10],
            "HBA":     [0, 20],
            "TPSA":    [0, 500],
            "RotB":    [0, 20],
            "Rings":   [0, 20],
            "ArRings": [0, 10],
            "Chiral":  [0, 10],
        },
        "max_total_products": 5,
    }
    submit_resp = client.post("/api/enumerate/site", json=payload)
    assert submit_resp.status_code == 200, submit_resp.text
    job_id = submit_resp.json()["job_id"]

    poll_resp = client.get(f"/api/jobs/{job_id}")
    assert poll_resp.status_code == 200
    body = poll_resp.json()
    assert body["status"] == "SUCCESS", f"Job failed: {body}"
    assert len(body["result"]["complete"]) >= 1


# ---------------------------------------------------------------------------
# Cancel endpoint (local mode)
# ---------------------------------------------------------------------------

def test_cancel_nonexistent_job_local_mode(client: TestClient):
    """In local mode, cancelling a nonexistent job returns 400."""
    resp = client.post("/api/jobs/nonexistent-job-id/cancel")
    assert resp.status_code == 400


def test_server_submission_applies_limits_before_task_creation(monkeypatch):
    """The asynchronous path limits the payload before creating a Cloud Task."""
    captured = {}

    def fake_create(job_id, job_type, params):
        captured["job_id"] = job_id
        captured["job_type"] = job_type
        captured.update(params)

    monkeypatch.setattr(routes, "USE_CELERY", True)
    monkeypatch.setattr(routes, "task_name_for", lambda job_id: f"tasks/{job_id}")
    monkeypatch.setattr(routes.job_store, "create", lambda *args: None)
    monkeypatch.setattr(routes, "create_enumeration_task", fake_create)
    monkeypatch.setattr(routes, "apply_server_limits", lambda params, _: {
        **params,
        "max_total_products": 500,
    })

    response = asyncio.run(routes.submit_molecule_enumeration(MoleculeRequest(
        molecule="CCO", bb_source="test", reaction_tags=["amide"], max_total_products=None,
    )))

    assert response.job_id == captured["job_id"]
    assert captured["max_total_products"] == 500


def test_molport_submission_fans_out_one_task_per_shard(monkeypatch, tmp_path):
    """A logical Molport source queues one child task for every processed shard."""
    captured = {"children": []}

    class Repository:
        def shard_paths(self):
            return [tmp_path / "a_processed.sdf", tmp_path / "b_processed.sdf"]

    monkeypatch.setattr(routes, "USE_CELERY", True)
    monkeypatch.setattr(routes, "apply_server_limits", lambda params, _: {**params, "max_bbs_per_frag": 2})
    monkeypatch.setattr(routes, "ShardedBBRepository", Repository)
    monkeypatch.setattr(routes, "get_repository", lambda _: Repository())
    monkeypatch.setattr(routes.job_store, "create_fanout", lambda *args: captured.update(parent=args))
    monkeypatch.setattr(routes, "molport_shard_task_name_for", lambda job_id, shard_id: f"tasks/{job_id}/{shard_id}")
    monkeypatch.setattr(routes, "molport_merge_task_name_for", lambda job_id: f"tasks/{job_id}/merge")
    monkeypatch.setattr(
        routes,
        "create_molport_shard_task",
        lambda job_id, shard_id, shard_name, params: captured["children"].append((job_id, shard_id, shard_name, params)),
    )

    response = asyncio.run(routes.submit_molecule_enumeration(MoleculeRequest(
        molecule="CCO", bb_source="molport_full", reaction_tags=["amide"], max_bbs_per_frag=2,
    )))

    assert len(captured["children"]) == 2
    assert [child[2] for child in captured["children"]] == ["a_processed.sdf", "b_processed.sdf"]
    assert captured["parent"][1]["0"].endswith("/0")
    assert captured["parent"][3]["max_bbs_per_frag"] == 2
    assert response.job_id == captured["parent"][0]


def test_pending_and_batch_status_do_not_fetch_result_objects(client, monkeypatch):
    monkeypatch.setattr(routes, "USE_CELERY", True)
    jobs = {
        "pending": {"owner": "standalone:local", "status": "PENDING"},
        "done": {"owner": "standalone:local", "status": "SUCCESS", "result_ref": {}},
    }
    monkeypatch.setattr(routes.job_store, "get", jobs.get)

    def unexpected_read(*_):
        pytest.fail("Status-only requests must not fetch Cloud Storage objects")

    monkeypatch.setattr(routes.job_store, "load_result", unexpected_read)
    assert client.get("/api/jobs/pending").json()["status"] == "PENDING"
    response = client.post("/api/jobs/batch-status", json={"job_ids": ["pending", "done"]})
    assert [job["status"] for job in response.json()["jobs"]] == ["PENDING", "SUCCESS"]
