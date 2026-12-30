"""Single-file replay delivery. Pending files are the durable queue."""
import asyncio
import hashlib
import logging
import re

import aiohttp
import discord

from services.channel_policy import send_to_allowed_channel
from views.replays import ROOT, MAX_BYTES

URL = "https://www.rlesport.gg/hooks/sixmans-replay"
logger = logging.getLogger(__name__)


async def alert(cog, path, reason):
    guild = cog.bot.get_guild(int(path.parents[1].name))
    if not guild:
        return
    _, staff = cog.guild_store.tracker_channels(guild.id)
    channel = guild.get_channel(staff) if staff else None
    if not cog._review_channel_ready(guild, channel):
        return
    sent = await send_to_allowed_channel(
        channel, staff, f"**Replay held for review** | Series `{path.parent.name}`\n"
        f"File `{path.stem}` | {reason}. Original retained. Please check the file with the uploader.",
        allowed_mentions=discord.AllowedMentions.none())
    if sent is not None:
        path.replace(path.with_suffix(".held"))


def checked_bytes(path, digest):
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if 0 < len(data) <= MAX_BYTES and hashlib.sha256(data).hexdigest() == digest:
        return data
    return None


async def deliver_replay(path, archive, session, key, cog):
    guild, mid = path.parents[1].name, path.parent.name
    name = re.fullmatch(r"([0-9]+)-([a-f0-9]{64})", path.stem)
    if not name or not guild.isdecimal() or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", mid):
        return
    if path.suffix == ".alert":
        await alert(cog, path, "Rejected by rlesport (HTTP 400)")
        return
    if path.suffix != ".replay":
        return
    uploader, digest = name.groups()
    data = await asyncio.to_thread(checked_bytes, path, digest)
    test = archive.replay_test_flag(mid, guild, uploader)
    if test is None:
        return
    if data is None:
        pending = path.with_suffix(".invalid")
        path.replace(pending)
        await alert(cog, pending, "Invalid file size or checksum")
        return
    headers = {
        "Authorization": f"Bearer {key}", "Content-Type": "application/octet-stream",
        "Content-Length": str(len(data)), "X-Match-Id": mid, "X-Guild-Id": guild,
        "X-Uploader-Id": uploader, "X-Sha256": digest, "X-Test": str(test).lower(),
    }
    async with session.post(URL, data=data, headers=headers, allow_redirects=False) as response:
        if response.status == 400:
            pending = path.with_suffix(".alert")
            path.replace(pending)
            await alert(cog, pending, "Rejected by rlesport (HTTP 400)")
        elif response.status == 200 and (await response.read()).strip() == b"OK":
            # Persist the slot before removing bytes. A crash can only cause a duplicate.
            path.with_suffix(".sent").touch()
            path.unlink()
            logger.info("Replay acknowledged for %s (%s)", mid, digest)
            return True
        else:
            logger.warning("Replay pending for %s (HTTP %s)", mid, response.status)
    return False


def pending_files():
    return sorted(p for p in ROOT.glob("*/*/*") if p.suffix in {".replay", ".alert", ".invalid"})


async def replay_loop(archive, key, cog):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as session:
        while True:
            try:
                paths = await asyncio.to_thread(pending_files)
                for path in paths:
                    try:
                        if path.suffix == ".invalid":
                            await alert(cog, path, "Invalid file size or checksum")
                        else:
                            await deliver_replay(path, archive, session, key, cog)
                    except Exception as exc:
                        logger.warning("Replay retained for %s (%s)", path.parent.name, type(exc).__name__)
            except OSError:
                logger.exception("Cannot scan replay files")
            await asyncio.sleep(60)
