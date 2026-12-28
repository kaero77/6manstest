"""Single ordered uploader. No network traffic until explicitly enabled."""
import asyncio
import logging
import os
import sqlite3

import aiohttp

URL = "https://www.rlesport.gg/hooks/sixmans-bot"
logger = logging.getLogger(__name__)


async def deliver_one(archive, session, key):
    event = archive.oldest()
    if not event:
        return None
    async with session.post(URL, json=event, allow_redirects=False,
                            headers={"Authorization": f"Bearer {key}"}) as response:
        if not 200 <= response.status < 300 or (await response.read()).strip() != b"OK":
            logger.warning("rlesport did not acknowledge %s (HTTP %s)", event["event_id"], response.status)
            return False
    archive.acknowledge(event["event_id"])
    return True


async def upload_loop(archive, key):
    delay = 2
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        while True:
            try:
                result = await deliver_one(archive, session, key)
            except (aiohttp.ClientError, asyncio.TimeoutError, sqlite3.Error, OSError) as exc:
                logger.warning("rlesport delivery interrupted (%s). Retrying.", type(exc).__name__)
                result = False
            if result is False:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)
            else:
                delay = 2
                await asyncio.sleep(1 if result is None else 0)


def start_uploader(archive):
    if os.getenv("RLESPORT_ENABLED") != "1":
        return None
    key = os.getenv("RLESPORT_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable():
        logger.error("rlesport disabled. Check RLESPORT_KEY. Events remain queued.")
        return None
    return asyncio.create_task(upload_loop(archive, key), name="rlesport-uploader")
