"""Queue, per-document lock with heartbeat, and job liveness checks.

While a worker processes a document it holds a Redis lock that a background thread renews
every HEARTBEAT_EVERY seconds. If the worker dies (crash, OOM, restart) the lock expires within
LOCK_TTL seconds, and the maintenance loop (app.maintenance) re-queues the document.
The lock also guarantees that two runs of the same document never overlap.
"""
import threading
import uuid
from functools import lru_cache

from redis import Redis
from rq import Queue, Retry
from rq.exceptions import NoSuchJobError
from rq.job import Job

from .config import settings

LOCK_TTL = 60
HEARTBEAT_EVERY = 15
MAX_ATTEMPTS = 3
ALIVE_JOB_STATES = {"queued", "deferred", "scheduled"}

_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_EXTEND = ("if redis.call('get', KEYS[1]) == ARGV[1] then "
           "return redis.call('expire', KEYS[1], ARGV[2]) end return 0")


@lru_cache
def redis_conn() -> Redis:
    return Redis.from_url(settings.redis_url)


def get_queue() -> Queue:
    return Queue("documents", connection=redis_conn(), default_timeout=3600)


def new_job_id(doc_id: str) -> str:
    return f"doc-{doc_id}-{uuid.uuid4().hex[:8]}"


def enqueue(func, doc_id: str, job_id: str) -> None:
    get_queue().enqueue(func, doc_id, job_id=job_id, retry=Retry(max=2, interval=[10, 60]))


def lock_key(doc_id: str) -> str:
    return f"invoicelens:lock:{doc_id}"


def is_locked(doc_id: str) -> bool:
    return bool(redis_conn().exists(lock_key(doc_id)))


def job_alive(job_id: str | None) -> bool:
    """True if the job is still waiting in Redis to be picked up."""
    if not job_id:
        return False
    try:
        return Job.fetch(job_id, connection=redis_conn()).get_status() in ALIVE_JOB_STATES
    except NoSuchJobError:
        return False


def is_running(doc) -> bool:
    """A worker holds the document, or its job is still waiting in the queue."""
    return is_locked(doc.id) or (doc.status == "queued" and job_alive(doc.job_id))


class DocumentLock:
    def __init__(self, doc_id: str):
        self.key, self.token = lock_key(doc_id), uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        if not redis_conn().set(self.key, self.token, nx=True, ex=LOCK_TTL):
            return False
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)
        self._thread.start()
        return True

    def _heartbeat(self) -> None:
        while not self._stop.wait(HEARTBEAT_EVERY):
            try:
                redis_conn().eval(_EXTEND, 1, self.key, self.token, LOCK_TTL)
            except Exception:  # noqa: BLE001  transient Redis error: try again next beat
                pass

    def release(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        try:
            redis_conn().eval(_RELEASE, 1, self.key, self.token)
        except Exception:  # noqa: BLE001  lock expires on its own
            pass
