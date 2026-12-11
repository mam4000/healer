from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier, RLock
from types import SimpleNamespace

from google.api_core.exceptions import PreconditionFailed, ServiceUnavailable
import pytest

from healer.web import job_store


@pytest.fixture
def store(monkeypatch):
    lock = RLock()
    docs, objects = {}, {}

    def read(job_id):
        with lock:
            return deepcopy(docs.get(job_id))

    def ref(job_id):
        return SimpleNamespace(
            get=lambda **_: SimpleNamespace(to_dict=lambda: read(job_id)),
            create=lambda job: docs.update({job_id: deepcopy(job)}),
            id=job_id,
        )

    def transaction(fn):
        def apply(tx):
            with tx:
                # Firestore returns a snapshot inside the transaction.
                return fn(SimpleNamespace(set=lambda ref, job: docs.update({ref.id: deepcopy(job)})))
        return apply

    # The fake serializes transactions and returns snapshots, as the SDK does.
    monkeypatch.setattr(job_store, "_ref", ref)
    monkeypatch.setattr(job_store, "_db", lambda: SimpleNamespace(transaction=lambda: lock))
    monkeypatch.setattr(job_store.firestore, "transactional", transaction)

    class Blob:
        generation = 1

        def __init__(self, name):
            self.name = name

        def upload_from_string(self, value, *, content_type, if_generation_match):
            assert if_generation_match == 0
            with lock:
                if self.name in objects:
                    raise PreconditionFailed("already exists")
                objects[self.name] = value.encode()

        def reload(self):
            assert self.name in objects

        def download_as_bytes(self):
            return objects[self.name]

    monkeypatch.setattr(job_store, "_bucket", lambda: SimpleNamespace(blob=lambda name, **_: Blob(name)))
    return docs, objects


def test_concurrent_shards_and_retry_can_resume_merge(store, monkeypatch):
    job_store.create_fanout("j", {"a": "task-a", "b": "task-b"}, "merge", {}, "owner")
    upload = job_store._upload
    ready = Barrier(2)

    def simultaneous_upload(*args):
        result = upload(*args)
        ready.wait(timeout=5)
        return result

    monkeypatch.setattr(job_store, "_upload", simultaneous_upload)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(job_store.record_shard_success, "j", shard, [shard]) for shard in ("a", "b")]
        assert sorted(attempt.result(timeout=5) for attempt in attempts) == [False, True]

    # The last worker may stop before enqueueing. Retrying needs no upload.
    assert job_store.record_shard_success("j", "b", None)
    assert job_store.get("j")["completed_shards"] == ["a", "b"]
    assert len(store[1]) == 2


def test_retry_reuses_upload_when_firestore_commit_fails(store, monkeypatch):
    job_store.create("j", "task", "owner")
    with monkeypatch.context() as patch:
        def unavailable():
            raise ServiceUnavailable("temporarily unavailable")

        patch.setattr(job_store, "_db", lambda: SimpleNamespace(transaction=unavailable))
        with pytest.raises(job_store.JobStoreUnavailableError):
            job_store.publish_result("j", {"attempt": 1})
    assert job_store.get("j")["status"] == "PENDING"
    assert job_store.publish_result("j", {"attempt": 2})
    assert job_store.load_result(job_store.get("j")["result_ref"]) == {"attempt": 1}


def test_cancellation_wins_during_result_upload(store, monkeypatch):
    job_store.create("j", "task", "owner")
    upload = job_store._upload

    def cancel_after_upload(*args):
        ref = upload(*args)
        assert job_store.update("j", status="CANCELLED")
        return ref

    monkeypatch.setattr(job_store, "_upload", cancel_after_upload)
    assert not job_store.publish_result("j", {})
    assert job_store.get("j")["status"] == "CANCELLED"
    assert "result_ref" not in job_store.get("j")


def test_expired_job_cannot_be_read_or_refreshed(store):
    docs, _ = store
    job_store.create("j", "task", "owner")
    docs["j"]["expires_at"] = job_store._now() - timedelta(seconds=1)
    assert job_store.get("j") is None
    assert not job_store.update("j", status="STARTED")
