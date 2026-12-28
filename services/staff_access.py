"""Reconcile only the Discord permission bits managed by /setup staffrole."""

import asyncio
import logging
from collections import defaultdict

import discord

logger = logging.getLogger(__name__)
TEXT = ("view_channel", "send_messages", "read_message_history")
VOICE = ("view_channel", "connect")


class StaffAccess:
    def __init__(self, store, channels):
        self.store = store
        self.channels = channels
        self.locks = defaultdict(asyncio.Lock)

    async def forget_deleted(self, gid, cid):
        async with self.locks[gid]:
            records = self.store.staff_overwrites(gid)
            remaining = {k: v for k, v in records.items() if not k.endswith(f":{cid}")}
            if len(remaining) != len(records):
                self.store.save_staff_access(gid, self.store.staff_role(gid), remaining)

    def targets(self, gid):
        targets = {}
        for queue in self.store.list_scrim_channels(gid):
            targets[queue] = TEXT
            for match in self.channels.get_matches_for_channel(queue):
                for cid in (match.lobby_voice_id, match.voice_orange_id, match.voice_blue_id):
                    if cid:
                        targets[cid] = VOICE
        _, review = self.store.tracker_channels(gid)
        if review:
            targets[review] = TEXT
        return targets

    async def sync(self, guild, *, change=False, role=None, created=()):
        gid = guild.id
        async with self.locks[gid]:
            rid = self.store.staff_role(gid)
            records = self.store.staff_overwrites(gid)
            if change:
                rid = role.id if role else None
                self.store.save_staff_access(gid, rid, records)
            if not rid and not records:
                return []
            targets = self.targets(gid) if rid else {}
            fresh = {ch.id: ch for ch in created}
            failed = []
            # Restore the previous role first. Retain failed work for the next sync.
            for key, previous in list(records.items()):
                old, cid = map(int, key.split(":"))
                if old == rid and cid in targets:
                    continue
                old_role = guild.get_role(old)
                try:
                    if old_role:
                        channel = await guild.fetch_channel(cid)
                        overwrite = channel.overwrites_for(old_role)
                        for field, value in previous.items():
                            if getattr(overwrite, field) is True:
                                setattr(overwrite, field, value)
                        await channel.set_permissions(old_role, overwrite=None if overwrite.is_empty() else overwrite,
                                                      reason="Restore previous 6 Mans staff access")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    failed.append(cid)
                    continue
                del records[key]
                self.store.save_staff_access(gid, rid, records)

            current = guild.get_role(rid) if rid else None
            if not current or current.is_default():
                return failed
            for cid, fields in targets.items():
                channel = fresh.get(cid) or guild.get_channel(cid)
                expected = discord.VoiceChannel if fields == VOICE else discord.TextChannel
                if not isinstance(channel, expected):
                    failed.append(cid)
                    continue
                overwrite = channel.overwrites_for(current)
                changes = {f: getattr(overwrite, f) for f in fields if getattr(overwrite, f) is not True}
                if not changes:
                    continue
                key = f"{rid}:{cid}"
                # Persist the original values before Discord can change them.
                records[key] = {**changes, **records.get(key, {})}
                self.store.save_staff_access(gid, rid, records)
                for field in changes:
                    setattr(overwrite, field, True)
                try:
                    await channel.set_permissions(current, overwrite=overwrite, reason="6 Mans moderation access")
                except discord.HTTPException:
                    failed.append(cid)
            if failed:
                logger.warning("Staff permissions incomplete in guild %s for channels %s", gid, failed)
            return failed
