"""Ask again when a server answers too slowly, so one hiccup does not end a whole run."""
from __future__ import annotations

import logging
import time
from typing import Callable

import httpx

logger = logging.getLogger("finmeta.retry")

WAITS = (5.0, 15.0)     # seconds before the second and the third try


def read(ask: Callable[[], httpx.Response]) -> httpx.Response:
    """``ask()``, up to three times. Only for reads: a write that timed out may have been done.

    A server that refuses the connection is off, not slow: that is raised at once."""
    for wait in WAITS:
        try:
            return ask()
        except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError) as exc:
            logger.warning("No answer (%s), asking again in %.0fs", type(exc).__name__, wait)
            time.sleep(wait)
    return ask()
