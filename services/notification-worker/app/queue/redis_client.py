"""
redis_client.py — thin wrapper around the redis-py client.

Uses blocking BRPOP so the worker thread sleeps until a job arrives,
rather than busy-polling with sleep() calls.
"""

import json
from typing import Optional
import redis as redis_lib
from app import config


def connect_redis(**options) -> redis_lib.Redis:
    """Return a connected Redis client. Raises ConnectionError on failure."""
    client = redis_lib.Redis(
        host=config.REDIS_HOST,
        port=config.REDIS_PORT,
        decode_responses=True,
        **options,
    )
    client.ping()  # fast connectivity check — raises if Redis is unreachable
    return client


def enqueue_notification(client: redis_lib.Redis, job: dict) -> None:
    """Push a job dict as JSON onto the left end of the queue (LPUSH).

    The worker consumes from the right (BRPOP) so this is FIFO.
    """
    client.lpush(config.REDIS_QUEUE, json.dumps(job))


def dequeue_notification(
    client: redis_lib.Redis,
    timeout: Optional[int] = None,
) -> Optional[dict]:
    """Blocking pop from the right end of the queue.

    Returns a parsed job dict, or None if the timeout elapsed with no job.
    `timeout=0` blocks forever.
    """
    effective_timeout = timeout if timeout is not None else config.POLL_TIMEOUT
    result = client.brpop(config.REDIS_QUEUE, timeout=effective_timeout)
    if result is None:
        return None
    # result is (queue_name, raw_json)
    _, raw = result
    return json.loads(raw)
