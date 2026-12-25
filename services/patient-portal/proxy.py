"""
Thin safe HTTP proxy to backend clinical services.
"""
import logging, os
import httpx

log     = logging.getLogger('portal.proxy')
TIMEOUT = httpx.Timeout(8.0)

UNAVAILABLE = "Health records temporarily unavailable"


async def post(url: str, payload: dict):
    """JSON body, or None on error — callers should handle gracefully."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.post(url, json=payload)
            r.raise_for_status()
            return r.json()
    except Exception as e:
        log.debug(f"POST {url} → {type(e).__name__}: {e}")
        return None
