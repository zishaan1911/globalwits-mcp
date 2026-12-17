"""A repeating double beep for when someone has to act in a GlobalWits window."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
import sys

BEEP_EVERY_S = 5.0


def _beep_beep() -> None:
    if sys.platform == "win32":
        import winsound

        for _ in range(2):
            winsound.Beep(1000, 250)
    else:
        print("\a\a", end="", file=sys.stderr, flush=True)


@contextlib.asynccontextmanager
async def beeping() -> AsyncIterator[None]:
    """Beep twice every few seconds until the block ends."""

    async def repeat() -> None:
        while True:
            with contextlib.suppress(Exception):  # no sound device
                await asyncio.to_thread(_beep_beep)
            await asyncio.sleep(BEEP_EVERY_S)

    task = asyncio.create_task(repeat())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
