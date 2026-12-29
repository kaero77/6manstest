import asyncio
import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from cogs.scrim import ScrimCog
from config import load_config
from leaderboard import LeaderboardCog
from models.guild_store import GuildStore
from models.player_store import PlayerStore
from models.rank_roles_store import RankRolesStore
from ping_panel import PingPanelCog, QueuePingView
from queue_manager import QueueManager
from services.channel_policy import send_to_allowed_channel
from services.process_lock import ProcessLock
from services.rlesport import start_uploader
from system_control import SystemControlCog
from views import register_persistent_views
from views.tracker import TrackerReview
from views.replays import ReplayButton

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("scrim-bot")


class ChannelRestrictedCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        cid = interaction.channel_id
        data = interaction.data or {}
        reason = "This channel is disabled. Staff can run `/setup queuepanel` here."
        if guild and cid and isinstance(interaction.channel, discord.TextChannel):
            store = self.client.guild_store
            cog = self.client.scrim_cog
            match = cog.channels.find_match_in_channel(cid) if cog else None
            if match and match.text_channel_id == cid:
                if (data.get("name") in {"forceend", "fixscrimaccess"}
                        and store.is_scrim_channel(guild.id, match.lobby_channel_id)):
                    return True
                reason = "Use the queue channel for this command."
            elif data.get("name") == "setup" and not interaction.permissions.manage_guild:
                reason = "You need Manage Server to configure this bot."
            elif data.get("name") in {"linktracker", "verifytracker"} and store.tracker_channels(guild.id)[0]:
                link, staff = store.tracker_channels(guild.id)
                if data["name"] == "linktracker":
                    if cid == link:
                        return True
                    reason = f"Submit your Tracker in <#{link}>."
                elif cid == staff:
                    return True  # The command also checks owner/admin permissions.
                else:
                    reason = "Use the private Tracker review channel."
            elif store.is_scrim_channel(guild.id, cid):
                return True
            elif data.get("name") == "setup" and interaction.type == discord.InteractionType.application_command:
                options = data.get("options", [])
                if len(options) == 1 and options[0].get("name") in {"scrimchannel", "queuepanel", "trackerchannels", "trackercooldown", "staffrole", "queuerank"}:
                    return True
        if not interaction.response.is_done():
            if interaction.type == discord.InteractionType.autocomplete:
                await interaction.response.autocomplete([])
            else:
                await interaction.response.send_message(
                    reason, ephemeral=True
                )
        return False


class ScrimBot(commands.Bot):
    _upload_task: asyncio.Task | None = None

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = os.getenv("ENABLE_PREFIX_RANKCHECK") == "1"
        intents.members = True
        intents.guilds = True
        intents.voice_states = True
        super().__init__(command_prefix="!", intents=intents, tree_cls=ChannelRestrictedCommandTree)
        self.config = load_config()
        self.store = PlayerStore(Path("data/players.json"))
        self.guild_store = GuildStore(Path("data/guilds.json"))
        self.rank_roles_store = RankRolesStore(Path("data/rank_roles.json"))
        self.scrim_cog: ScrimCog | None = None
        self.queue_manager: QueueManager | None = None
        self._guilds_synced = False
        self._sync_failure_reported = False

    async def close(self) -> None:
        """Close the shared SQLite connection before discord.py shuts down."""
        if self._upload_task is not None:
            self._upload_task.cancel()
            await asyncio.gather(self._upload_task, return_exceptions=True)
            self._upload_task = None
        queue_manager = self.queue_manager
        if queue_manager is not None:
            try:
                queue_manager.close()
            except Exception:
                logger.exception("Could not close the queue database cleanly")
            finally:
                self.queue_manager = None
        await super().close()

    async def setup_hook(self) -> None:
        self.scrim_cog = ScrimCog(self, self.config, self.store, self.guild_store, self.rank_roles_store)
        await self.add_cog(self.scrim_cog)
        await self.add_cog(LeaderboardCog(self, self.store, self.guild_store))
        await self.add_cog(SystemControlCog(self))
        await self.add_cog(PingPanelCog(self))

        self.queue_manager = QueueManager(self.scrim_cog)
        self.scrim_cog.queue_manager = self.queue_manager
        archive = self.queue_manager.series_archive()
        archive.recover(self.store)
        self.scrim_cog.match_history.attach_archive(archive)
        self.store.series_archive = archive
        self.scrim_cog.prepare_startup_recovery()
        self._upload_task = start_uploader(archive, self.scrim_cog)

        register_persistent_views(self, self.scrim_cog)
        self.add_view(TrackerReview(self.scrim_cog))
        self.add_dynamic_items(ReplayButton)

        # Don't keep commands in global scope — we'll push them per-guild in on_ready
        self.tree.clear_commands(guild=None)

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (id=%s)", self.user, self.user.id if self.user else "?")
        logger.info("Active in %s server(s)", len(self.guilds))

        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.competing,
                name="6 Mans South Africa",
                details="Competitive",
                state="Queue Open",
            ),
            status=discord.Status.online,
        )

        if not self._guilds_synced:
            sync_failed = False
            try:
                # Remove stale global commands from Discord's API
                await self.tree.sync(guild=None)
                logger.info("Cleared stale global commands from Discord API")
            except Exception:
                logger.exception("Could not clear stale global commands; will retry guild command sync")
                sync_failed = True

            for guild in self.guilds:
                try:
                    # Re-register commands idempotently so a partial sync can be retried.
                    for cog in self.cogs.values():
                        for cmd in cog.get_app_commands():
                            self.tree.add_command(cmd, guild=guild, override=True)
                    synced = await self.tree.sync(guild=guild)
                    logger.info("Synced %d commands to guild %s", len(synced), guild.name)
                except Exception:
                    logger.exception("Command sync failed for guild %s; will retry on reconnect", guild.id)
                    sync_failed = True

            self._guilds_synced = not sync_failed
            if sync_failed and not self._sync_failure_reported:
                channel = self.get_channel(self.config.bot_channel_id)
                if isinstance(channel, discord.TextChannel) and self.guild_store.is_scrim_channel(channel.guild.id, channel.id):
                    try:
                        await send_to_allowed_channel(
                            channel,
                            self.config.bot_channel_id,
                            "⚠️ Slash-command sync failed. The bot will retry automatically; check its logs if commands stay unavailable.",
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                    except discord.HTTPException:
                        logger.exception("Could not post command-sync warning to the configured bot channel")
                self._sync_failure_reported = True
            elif not sync_failed:
                self._sync_failure_reported = False

        for gid in self.guild_store.all_guild_ids():
            for ch_id in self.guild_store.get_ping_buttons(gid):
                if self.guild_store.is_scrim_channel(gid, ch_id):
                    self.add_view(QueuePingView(self.scrim_cog, ch_id))

        if self.queue_manager is not None:
            await self.scrim_cog.recover_interrupted_matches()
            self.scrim_cog.restore_persisted_queues()
            await self.queue_manager.restore_all_panels()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if self.scrim_cog is not None:
            await self.scrim_cog.recover_interrupted_matches(guild.id)
        try:
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            logger.info("Joined %s — synced %d guild commands", guild.name, len(synced))
        except discord.HTTPException as exc:
            logger.error("Failed guild sync for %s: %s", guild.id, exc)


async def main() -> None:
    lock = ProcessLock(Path("data/bot.lock"))
    lock.acquire()
    try:
        bot = ScrimBot()
        async with bot:
            await bot.start(bot.config.token)
    finally:
        lock.release()


if __name__ == "__main__":
    asyncio.run(main())
