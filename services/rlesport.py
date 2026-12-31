"""Single ordered uploader. No network traffic until explicitly enabled."""
import asyncio
import logging
import os
import sqlite3

import aiohttp
import discord

from services.tracker import approved_tracker
from services.channel_policy import send_to_allowed_channel

URL = "https://www.rlesport.gg/hooks/sixmans-bot"
logger = logging.getLogger(__name__)


def fill_missing_names(event, cog):
    # Pre-update queued records had no names. Never invent a live identity.
    guild = cog.bot.get_guild(int(event["guild_id"])) if cog else None
    for player in event.get("players", []):
        uid = int(player["discord_id"])
        if not (player.get("discord_name") or "").strip():
            member = guild.get_member(uid) if guild else None
            if member:
                player["discord_name"] = member.display_name
            elif event["test"]:
                player["discord_name"] = "Unknown player"
            else:
                return False
        if cog and not player.get("tracker_url"):
            profile = cog.store.get(uid)
            link = approved_tracker(profile)
            if link and player.get("rl_name") in (None, "", profile.rl_name):
                player.update(rl_name=profile.rl_name, tracker_url=link)
    return True


async def notify_staff(archive, cog):
    for event, reason in list(archive.pending_alerts()):
        guild = cog.bot.get_guild(int(event["guild_id"]))
        if not guild:
            continue
        _, staff_id = cog.guild_store.tracker_channels(guild.id)
        channel = guild.get_channel(staff_id) if staff_id else None
        if not cog._review_channel_ready(guild, channel):
            continue
        detail = discord.utils.escape_markdown(discord.utils.escape_mentions(reason))
        subject = event.get("match_id") or event["type"]
        try:
            sent = await send_to_allowed_channel(
                channel, staff_id,
                f"**rlesport upload held for review** | {subject}\n"
                f"Event `{event['event_id']}` | {'Test' if event['test'] else 'Live'}\n"
                f"{detail[:500]}\nThe original is saved. Later uploads can continue.",
                allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
        except discord.HTTPException:
            logger.warning("Could not alert staff for event %s", event["event_id"])
            continue
        if sent is not None:
            archive.alerted(event["event_id"])


async def alert_loop(archive, cog):
    while True:
        try:
            await notify_staff(archive, cog)
        except sqlite3.Error:
            logger.exception("Cannot read or update pending rlesport alerts")
        await asyncio.sleep(30)


async def deliver_one(archive, session, key, cog=None):
    event = archive.oldest()
    if not event:
        return None
    if not fill_missing_names(event, cog):
        archive.reject(event["event_id"], "Missing Discord name in an older live series.")
        logger.warning("Missing Discord name for rlesport event %s", event["event_id"])
        return True
    async with session.post(URL, json=event, allow_redirects=False,
                            headers={"Authorization": f"Bearer {key}"}) as response:
        if response.status == 400:
            text = (await response.read()).decode("utf-8", errors="replace").replace(key, "[redacted]")
            reason = " ".join(text.split())[:400] or "No reason supplied"
            archive.reject(event["event_id"], "HTTP 400 - " + reason)
            logger.warning("rlesport rejected event %s (HTTP 400). Saved for review.", event["event_id"])
            return True
        if response.status != 200 or (await response.read()).strip() != b"OK":
            logger.warning("rlesport did not acknowledge %s (HTTP %s)", event["event_id"], response.status)
            return False
    archive.acknowledge(event["event_id"])
    return True


async def upload_loop(archive, key, cog=None):
    delay = 2
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        while True:
            try:
                result = await deliver_one(archive, session, key, cog)
            except (aiohttp.ClientError, asyncio.TimeoutError, sqlite3.Error, OSError) as exc:
                logger.warning("rlesport delivery interrupted (%s). Retrying.", type(exc).__name__)
                result = False
            if result is False:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)
            else:
                delay = 2
                await asyncio.sleep(1 if result is None else 0)


async def run_workers(archive, key, cog):
    await cog.bot.wait_until_ready()
    workers = [asyncio.create_task(alert_loop(archive, cog))]
    if os.getenv("RLESPORT_REPLAYS_ENABLED") == "1":
        from services.replay_delivery import replay_loop
        workers.append(asyncio.create_task(replay_loop(archive, key, cog)))
    try:
        await upload_loop(archive, key, cog)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def start_uploader(archive, cog=None):
    if os.getenv("RLESPORT_ENABLED") != "1":
        return None
    key = os.getenv("RLESPORT_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable():
        logger.error("rlesport disabled. Check RLESPORT_KEY. Events remain queued.")
        return None
    return asyncio.create_task(run_workers(archive, key, cog), name="rlesport-uploader")
