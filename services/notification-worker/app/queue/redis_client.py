"""
redis_client.py — thin wrapper around the redis-py client.

Uses BLMOVE so a claimed job stays recoverable until the worker acknowledges it.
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

    The worker claims from the right so this is FIFO.
    """
    client.lpush(config.REDIS_QUEUE, json.dumps(job))


def claim_notification(
    client: redis_lib.Redis,
    timeout: Optional[int] = None,
) -> Optional[str]:
    """Resume an unfinished claim or atomically move a ready job into flight."""
    inflight = client.lindex(config.REDIS_INFLIGHT, -1)
    if inflight is not None:
        return inflight
    effective_timeout = timeout if timeout is not None else config.POLL_TIMEOUT
    return client.blmove(config.REDIS_QUEUE, config.REDIS_INFLIGHT, effective_timeout, "RIGHT", "LEFT")


def finish_notification(client: redis_lib.Redis, claim: str, retry: Optional[dict] = None) -> None:
    """Acknowledge a completed claim or transfer it back to the ready queue."""
    if retry is None:
        client.lrem(config.REDIS_INFLIGHT, 1, claim)
        return
    # Publish the retry before removing the claim so a failed LPUSH leaves it recoverable.
    client.eval(
        """
        if redis.call('LPOS', KEYS[1], ARGV[1]) == false then return 0 end
        redis.call('LPUSH', KEYS[2], ARGV[2])
        return redis.call('LREM', KEYS[1], 1, ARGV[1])
        """,
        2, config.REDIS_INFLIGHT, config.REDIS_QUEUE, claim, json.dumps(retry),
    )
