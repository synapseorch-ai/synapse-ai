"""A heartbeat woken on a worker, started by the API server's scheduler (F1769).

In scale mode the scheduler runs in the API server, while agent turns run on the workers. A task an agent adds on a
worker brings each heartbeat it wakes to now in the shared store (`core.boards.heartbeat.wake_for`, which the worker
installs at startup with `publisher`), and the worker publishes their ids here. The API server `listen`s and hands
them to its scheduler's `wake`, which starts them through its tick, as a wake in its own process does (F1768).

A publish that fails is only logged: the heartbeat is already due in the store, so the scheduler's next tick starts it.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

CHANNEL = "synapse:schedules:woken"
#: How long the listener waits before subscribing again after Redis dropped it.
_RETRY_SECONDS = 5


async def publish(redis: Any, schedule_ids: list[str]) -> None:
    """Tell every API server these heartbeats are due now."""
    await redis.publish(CHANNEL, json.dumps({"ids": list(schedule_ids)}))


def publisher(redis: Any) -> Callable[[list[str]], None]:
    """The worker's `on_woken`: it is told from inside a card's add, so it never waits there; the publish runs on."""
    pending: set[asyncio.Task] = set()

    def _told(schedule_ids: list[str]) -> None:
        task = asyncio.get_running_loop().create_task(_publish_quietly(redis, schedule_ids))
        pending.add(task)
        task.add_done_callback(pending.discard)

    return _told


async def _publish_quietly(redis: Any, schedule_ids: list[str]) -> None:
    try:
        await publish(redis, schedule_ids)
    except Exception as exc:  # noqa: BLE001 — due in the store already: the next tick starts it
        logger.warning("[Heartbeat] could not tell the scheduler of %s: %s", ", ".join(schedule_ids),
                       type(exc).__name__)


def listen(redis: Any, on_woken: Callable[[list[str]], None]) -> asyncio.Task:
    """The API server's side: each published wake is handed to `on_woken` (its scheduler's `wake`). Cancel the task
    to stop."""
    return asyncio.get_running_loop().create_task(_listen(redis, on_woken))


async def _listen(redis: Any, on_woken: Callable[[list[str]], None]) -> None:
    while True:
        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(CHANNEL)
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    ids = json.loads(message["data"]).get("ids") or []
                except (ValueError, AttributeError, TypeError):
                    continue
                on_woken([i for i in ids if isinstance(i, str)])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — Redis dropped the subscription: subscribe again
            logger.warning("[Heartbeat] the wake listener stopped (%s); subscribing again", type(exc).__name__)
            await asyncio.sleep(_RETRY_SECONDS)
        finally:
            try:
                await pubsub.aclose()
            except Exception:  # noqa: BLE001 — closing a dropped subscription
                pass
