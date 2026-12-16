"""Application shutdown coordination."""
import asyncio
import logging
import os

logger = logging.getLogger(__name__)

def shutdown_grace_seconds():
    try:
        value = float(os.getenv('HARNESS_SHUTDOWN_GRACE_SECONDS', '10'))
    except ValueError as exc:
        raise RuntimeError('HARNESS_SHUTDOWN_GRACE_SECONDS must be between 0 and 300') from exc
    if not 0 <= value <= 300:
        raise RuntimeError('HARNESS_SHUTDOWN_GRACE_SECONDS must be between 0 and 300')
    return value


def max_concurrent_runs():
    try:
        value = int(os.getenv('HARNESS_MAX_CONCURRENT_RUNS', '4'))
    except ValueError as exc:
        raise RuntimeError('HARNESS_MAX_CONCURRENT_RUNS must be between 1 and 100') from exc
    if not 1 <= value <= 100:
        raise RuntimeError('HARNESS_MAX_CONCURRENT_RUNS must be between 1 and 100')
    return value


async def drain_tasks(tasks, grace_seconds):
    active = {task for task in tasks if not task.done()}
    if not active:
        return
    _, pending = await asyncio.wait(active, timeout=grace_seconds)
    for task in pending:
        task.cancel()
    if pending:
        _, unfinished = await asyncio.wait(pending, timeout=2)
        if unfinished:
            logger.warning('Shutdown timed out while cancelling %d background task(s)', len(unfinished))
