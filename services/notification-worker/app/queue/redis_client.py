"""
redis_client.py — thin wrapper around the redis-py client.

Uses BLMOVE so a claimed job stays recoverable until the worker acknowledges it,
a ZSET delayed queue for exponential retry backoff, and a DLQ for poison pills.
"""

import json
import time
from typing import Optional
import redis as redis_lib
from app import config

_PROMOTE_DUE_LUA = """
local items = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 50)
for _, item in ipairs(items) do
    redis.call('LPUSH', KEYS[2], item)
    redis.call('ZREM', KEYS[1], item)
end
return #items
"""

_REQUEUE_IMMEDIATE_LUA = """
if redis.call('LPOS', KEYS[1], ARGV[1]) == false then return 0 end
redis.call('LPUSH', KEYS[2], ARGV[2])
return redis.call('LREM', KEYS[1], 1, ARGV[1])
"""

_REQUEUE_DELAYED_LUA = """
if redis.call('LPOS', KEYS[1], ARGV[1]) == false then return 0 end
redis.call('ZADD', KEYS[2], tonumber(ARGV[3]), ARGV[2])
return redis.call('LREM', KEYS[1], 1, ARGV[1])
"""

_DLQ_LUA = """
if redis.call('LPOS', KEYS[1], ARGV[1]) == false then return 0 end
redis.call('LPUSH', KEYS[2], ARGV[2])
return redis.call('LREM', KEYS[1], 1, ARGV[1])
"""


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


def promote_due_retries(client: redis_lib.Redis, now: Optional[float] = None) -> int:
    """Atomically move any delayed retries whose backoff elapsed back to the ready queue."""
    now_ts = now if now is not None else time.time()
    promoted = client.eval(_PROMOTE_DUE_LUA, 2, config.REDIS_DELAYED, config.REDIS_QUEUE, str(now_ts))
    return int(promoted or 0)


def claim_notification(
    client: redis_lib.Redis,
    timeout: Optional[int] = None,
) -> Optional[str]:
    """Resume an unfinished claim, promote due retries, or atomically move a ready job into flight."""
    inflight = client.lindex(config.REDIS_INFLIGHT, -1)
    if inflight is not None:
        return inflight

    promote_due_retries(client)

    effective_timeout = timeout if timeout is not None else config.POLL_TIMEOUT
    delayed_count = client.zcard(config.REDIS_DELAYED)
    if isinstance(delayed_count, (int, float)) and delayed_count > 0:
        effective_timeout = min(effective_timeout, 1)

    return client.blmove(config.REDIS_QUEUE, config.REDIS_INFLIGHT, effective_timeout, "RIGHT", "LEFT")


def finish_notification(
    client: redis_lib.Redis,
    claim: str,
    retry: Optional[dict] = None,
    delay_seconds: float = 0.0,
) -> None:
    """Acknowledge a completed claim or schedule it for retry (with optional backoff)."""
    if retry is None:
        client.lrem(config.REDIS_INFLIGHT, 1, claim)
        return
    payload = json.dumps(retry)
    if delay_seconds > 0:
        ready_at = time.time() + delay_seconds
        client.eval(
            _REQUEUE_DELAYED_LUA,
            2,
            config.REDIS_INFLIGHT,
            config.REDIS_DELAYED,
            claim,
            payload,
            str(ready_at),
        )
        return
    # Publish the retry before removing the claim so a failed LPUSH leaves it recoverable.
    client.eval(
        _REQUEUE_IMMEDIATE_LUA,
        2,
        config.REDIS_INFLIGHT,
        config.REDIS_QUEUE,
        claim,
        payload,
    )


def dead_letter_notification(client: redis_lib.Redis, claim: str, reason: str) -> int:
    """Atomically move an unprocessable or poison-pill claim from inflight to the DLQ."""
    envelope = json.dumps({
        "raw_claim": claim,
        "reason": reason,
        "dead_lettered_at": time.time(),
    })
    moved = client.eval(_DLQ_LUA, 2, config.REDIS_INFLIGHT, config.REDIS_DLQ, claim, envelope)
    return int(moved or 0)


def active_event_ids_in_redis(client: redis_lib.Redis) -> set[str]:
    """Inspect ready, inflight, and delayed Redis structures for event_ids currently queued."""
    tracked: set[str] = set()
    raw_items = (
        list(client.lrange(config.REDIS_QUEUE, 0, -1) or [])
        + list(client.lrange(config.REDIS_INFLIGHT, 0, -1) or [])
        + list(client.zrange(config.REDIS_DELAYED, 0, -1) or [])
    )
    for raw in raw_items:
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict) and parsed.get("event_id"):
            tracked.add(str(parsed["event_id"]))
    return tracked
