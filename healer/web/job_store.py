"""Firestore job state and immutable Cloud Storage results."""
import json
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from google.api_core.exceptions import GoogleAPIError, PreconditionFailed
from google.cloud import firestore, storage

RESULT_TTL_SECONDS = int(os.environ.get("HEALER_RESULT_TTL_SECONDS", "7200"))
TERMINAL = frozenset({"CANCELLED", "FAILURE", "SUCCESS"})


class JobStoreUnavailableError(RuntimeError):
    pass


@lru_cache
def _db():
    return firestore.Client(
        project=os.environ["HEALER_GCP_PROJECT"],
        database=os.environ.get("HEALER_FIRESTORE_DATABASE", "healer-jobs"),
    )


@lru_cache
def _bucket():
    return storage.Client(project=os.environ["HEALER_GCP_PROJECT"]).bucket(
        os.environ["HEALER_RESULTS_BUCKET"]
    )


def _ref(job_id):
    return _db().collection("healer_jobs").document(job_id)


def _now():
    return datetime.now(timezone.utc)


def _live(snapshot):
    job = snapshot.to_dict()
    return job if job and job["expires_at"] > _now() else None


def _refresh(job):
    job["expires_at"] = _now() + timedelta(seconds=RESULT_TTL_SECONDS)


def _create(job_id, job):
    _refresh(job)
    try:
        _ref(job_id).create(job)
    except GoogleAPIError as exc:
        raise JobStoreUnavailableError("Unable to create job") from exc


def create(job_id, task_name, owner):
    _create(job_id, {"status": "PENDING", "task_name": task_name, "owner": owner})


def create_fanout(job_id, shard_tasks, merge_task_name, params, owner):
    _create(job_id, {
        "status": "PENDING",
        "phase": "SCANNING",
        "owner": owner,
        "task_names": shard_tasks,
        "merge_task_name": merge_task_name,
        "params_json": json.dumps(params),
        "total_shards": len(shard_tasks),
        "completed_shards": [],
        "shard_results": {},
    })


def get(job_id):
    try:
        return _live(_ref(job_id).get())
    except GoogleAPIError as exc:
        raise JobStoreUnavailableError("Unable to read job") from exc


def _mutate(job_id, change):
    ref = _ref(job_id)

    @firestore.transactional
    def apply(tx):
        job = _live(ref.get(transaction=tx))
        if not job or job["status"] in TERMINAL:
            return False
        changed, result = change(job)
        if changed:
            _refresh(job)
            tx.set(ref, job)
        return result

    try:
        return apply(_db().transaction())
    except (GoogleAPIError, ValueError) as exc:
        # The transaction decorator wraps exhausted contention retries in ValueError.
        if isinstance(exc, ValueError) and not isinstance(exc.__cause__, GoogleAPIError):
            raise
        raise JobStoreUnavailableError("Unable to update job") from exc


def update(job_id, **changes):
    def change(job):
        job.update(changes)
        return True, True

    return _mutate(job_id, change)


def _upload(job_id, filename, value):
    name = f"jobs/{job_id}/{filename}"
    try:
        blob = _bucket().blob(name)
        try:
            blob.upload_from_string(
                json.dumps(value), content_type="application/json", if_generation_match=0,
            )
        except PreconditionFailed:
            # A previous attempt uploaded the object before its Firestore write.
            blob.reload()
        return {"name": name, "generation": str(blob.generation)}
    except GoogleAPIError as exc:
        raise JobStoreUnavailableError("Unable to upload job results") from exc


def load_result(ref):
    try:
        blob = _bucket().blob(ref["name"], generation=int(ref["generation"]))
        return json.loads(blob.download_as_bytes())
    except (GoogleAPIError, ValueError) as exc:
        raise JobStoreUnavailableError("Unable to read job results") from exc


def publish_result(job_id, result, **fields):
    job = get(job_id)
    if not job or job["status"] in TERMINAL:
        return False
    ref = _upload(job_id, "result.json", result)
    return update(job_id, status="SUCCESS", result_ref=ref, **fields)


def record_shard_success(job_id, shard_id, result):
    job = get(job_id)
    if not job or job["status"] in TERMINAL or shard_id not in job["task_names"]:
        return False
    ref = None
    if shard_id not in job["shard_results"]:
        ref = _upload(job_id, f"shards/{shard_id}.json", result)

    def change(current):
        refs = current["shard_results"]
        if shard_id in refs:
            return False, len(refs) == current["total_shards"]
        refs[shard_id] = ref
        ready = len(refs) == current["total_shards"]
        current.update(
            status="STARTED", phase="MERGING" if ready else "SCANNING",
            completed_shards=sorted(refs),
        )
        return True, ready

    return _mutate(job_id, change)


def record_shard_failure(job_id, shard_id):
    def change(job):
        if shard_id in job["shard_results"]:
            return False, False
        job.update(status="FAILURE", phase="FAILED", failed_shard=shard_id)
        return True, True

    return _mutate(job_id, change)
