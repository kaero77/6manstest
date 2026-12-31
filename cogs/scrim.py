import asyncio
import logging
import re
import secrets
import sqlite3
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from config import Config
from models.achievements import unlocked_achievements
from models.channel_manager import ChannelQueueManager
from models.guild_store import GuildStore
from models.match import ActiveMatch, MatchState, TeamSide
from models.match_history import MatchHistoryStore, MatchResult, PendingResult
from models.matchmaker import party_fits
from models.mmr import calculate_mmr_delta, team_average_mmr
from models.player_store import PlayerStore
from models.promotion import check_promotion_status, leaderboard_position
from models.queue import QueuedPlayer
from models.rank_roles_store import RankRolesStore
from models.ranks import (
    RANK_RULES_TEXT,
    Rank,
    mmr_to_rank,
    next_rank,
    prev_rank,
    queue_rank_choices,
    rank_choices,
)
from models.seasons import (
    is_season_key,
    season_awards,
    season_standings,
    season_values,
)
from services.channel_policy import send_to_allowed_channel
from services.embeds import (
    apply_branding,
    build_match_results_embeds,
    draft_embed,
    lobby_ready_embed,
    match_ready_embed,
    private_match_embed,
    rank_card_embed,
    team_vote_embed,
    winner_vote_embed,
)
from services.scrim_channels import (
    apply_scrim_permissions,
    create_lobby_channels,
    create_team_voice_channels,
    delete_scrim_channels,
    resolve_category,
    sanitize_channel_name,
)
from services.setup_validation import validate_guild_setup
from services.staff_access import StaffAccess
from services.team_formation import (
    draft_pick,
)
from services.tracker import approved_tracker
from services.voice import move_team_to_voice
from views.help import HelpView, help_embed
from views.match_views import (
    DraftPickView,
    LobbyReadyView,
    WinnerVoteView,
)
from views.staff_views import StaffActionConfirmView, StaffOverviewView
from views.replays import replay_view
from views.tracker import ConfirmName, TrackerReview

if TYPE_CHECKING:
    from queue_manager import QueueManager

logger = logging.getLogger(__name__)
QUEUE_INACTIVITY_TIMEOUT = timedelta(hours=1)
QUEUE_EXPIRY_CHECK_INTERVAL_SECONDS = 60


def is_owner_or_admin(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    if interaction.user.id == interaction.guild.owner_id:
        return True
    if isinstance(interaction.user, discord.Member):
        return interaction.user.guild_permissions.administrator
    return False


def is_owner_or_manager(interaction: discord.Interaction) -> bool:
    """Match commands registered with manage_guild permission while enforcing it in code."""
    if interaction.guild is None:
        return False
    if interaction.user.id == interaction.guild.owner_id:
        return True
    if isinstance(interaction.user, discord.Member):
        permissions = interaction.user.guild_permissions
        return permissions.administrator or permissions.manage_guild
    return False


class ScrimCog(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        config: Config,
        store: PlayerStore,
        guild_store: GuildStore,
        rank_roles_store: RankRolesStore | None = None,
    ) -> None:
        self.bot = bot
        self.config = config
        self.store = store
        self.guild_store = guild_store
        self.rank_roles_store = rank_roles_store or RankRolesStore(Path("data/rank_roles.json"))
        self.channels = ChannelQueueManager(max_size=config.queue_size)
        self.staff_access = StaffAccess(guild_store, self.channels)
        self._opening: set[int] = set()
        self._timeout_tasks: dict[str, asyncio.Task] = {}
        self._queue_expiry_task: asyncio.Task | None = None
        self.queue_manager: QueueManager | None = None
        self.match_history = MatchHistoryStore()
        for entry in self.match_history.pending_results():
            self.channels.result_locks.update(entry.snapshots)
            logger.warning("Unresolved match %s in guild %s. Use /recoverresult.", entry.match_id, entry.guild_id)
        self._startup_recovery_ids: set[str] = set()

    async def cog_load(self) -> None:
        self._queue_expiry_task = asyncio.create_task(self._queue_expiry_loop())

    def cog_unload(self) -> None:
        if self._queue_expiry_task is not None:
            self._queue_expiry_task.cancel()

    async def _queue_expiry_loop(self) -> None:
        try:
            await self.bot.wait_until_ready()
            while not self.bot.is_closed():
                await self.expire_inactive_queued_players()
                await asyncio.sleep(QUEUE_EXPIRY_CHECK_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Queue inactivity cleanup stopped unexpectedly")

    async def expire_inactive_queued_players(self, *, now: datetime | None = None) -> int:
        """Remove queue entries waiting for an hour and privately notify those players."""
        expired_by_channel = self.channels.inactive_queue_players(
            now=now,
            inactive_for=QUEUE_INACTIVITY_TIMEOUT,
        )
        removed_count = 0
        for channel_id, expired_players in expired_by_channel.items():
            queue = self.channels.get_queue(channel_id)
            expired_ids = {player.user_id for player in expired_players}
            remaining = [player for player in queue.list_players() if player.user_id not in expired_ids]

            if self.queue_manager is not None:
                try:
                    self.queue_manager.save_queue_roster(channel_id, remaining)
                except sqlite3.Error:
                    logger.exception("Could not persist inactivity cleanup for queue %s", channel_id)
                    continue

            for player in expired_players:
                if self.channels.leave(channel_id, player.user_id) is not None:
                    removed_count += 1

            channel = self.bot.get_channel(channel_id)
            guild = getattr(channel, "guild", None)
            for player in expired_players:
                member = guild.get_member(player.user_id) if guild is not None else None
                if member is None:
                    continue
                try:
                    await member.send(
                        "You were removed from the 6 Mans queue after an hour waiting. "
                        "Join again whenever you’re ready to play."
                    )
                except (discord.Forbidden, discord.HTTPException):
                    logger.info("Could not DM player %s about queue expiry", player.user_id)

            await self._refresh_panel(channel_id)
            logger.info("Removed %s inactive player(s) from queue %s", len(expired_players), channel_id)
        return removed_count

    def prepare_startup_recovery(self) -> None:
        if self.queue_manager is not None:
            self._startup_recovery_ids = {
                row["match_id"] for row in self.queue_manager.interrupted_matches()
            }

    def restore_persisted_queues(self) -> None:
        if self.queue_manager is None:
            return
        interrupted_channels = {
            entry["lobby_channel_id"] for entry in self.queue_manager.interrupted_matches()
        }
        for channel_id, players in self.queue_manager.persisted_queue_rosters().items():
            channel = self.bot.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            if channel_id in interrupted_channels or not self.guild_store.is_scrim_channel(channel.guild.id, channel_id):
                self.queue_manager.clear_queue_roster(channel_id)
                continue
            valid_players = []
            for player in players:
                profile = self.store.get(player.user_id)
                if (profile.rank is not None and approved_tracker(profile)
                        and not self._name_due(profile)):
                    valid_players.append(player)
            if self.channels.restore_queued_players(channel_id, valid_players):
                if len(valid_players) != len(players):
                    self.queue_manager.save_queue_roster(channel_id, valid_players)
            else:
                self.queue_manager.clear_queue_roster(channel_id)

    async def recover_interrupted_matches(self, guild_id: int | None = None) -> None:
        """Cancel pre-restart matches and retry cleanup of their tracked channels."""
        if self.queue_manager is None:
            return
        for entry in self.queue_manager.interrupted_matches():
            match_id = entry["match_id"]
            if match_id not in self._startup_recovery_ids:
                continue
            if guild_id is not None and entry["guild_id"] != guild_id:
                continue
            guild = self.bot.get_guild(entry["guild_id"])
            if guild is None:
                continue

            cleaned = True
            for channel_id in entry["channel_ids"]:
                if channel_id == entry["lobby_channel_id"] or self.guild_store.is_scrim_channel(guild.id, channel_id):
                    continue
                channel = guild.get_channel(channel_id)
                if channel is None:
                    continue
                try:
                    await channel.delete(reason=f"Recover interrupted 6-man match {match_id}")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    cleaned = False
                    logger.exception("Could not clean up restarted match %s channel %s", match_id, channel_id)

            terminal = entry["terminal"] or self.match_history.get_result(match_id) is not None
            queue_channel = guild.get_channel(entry["lobby_channel_id"])
            if isinstance(queue_channel, discord.TextChannel) and self.guild_store.is_scrim_channel(guild.id, entry["lobby_channel_id"]):
                if terminal:
                    notice = f"Match `{match_id}` had already ended before restart; leftover scrim channels were cleaned up."
                else:
                    notice = (
                        f"Match `{match_id}` was cancelled by a bot restart. No MMR was awarded; "
                        "players should rejoin the queue."
                    )
                try:
                    await send_to_allowed_channel(queue_channel, entry["lobby_channel_id"], notice)
                except discord.HTTPException:
                    logger.exception("Could not announce restart recovery for %s", match_id)

            if cleaned:
                try:
                    self.queue_manager.clear_queue_roster(entry["lobby_channel_id"])
                    self.queue_manager.clear_active_match(match_id)
                    self._startup_recovery_ids.discard(match_id)
                except sqlite3.Error:
                    logger.exception("Could not clear restart journal for %s", match_id)

    async def _refresh_panel(self, channel_id: int) -> None:
        if self.queue_manager:
            await self.queue_manager.refresh_panel(channel_id)

    def _cancel_timeout(self, match_id: str) -> None:
        task = self._timeout_tasks.pop(match_id, None)
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def refresh_all_queue_panels(self) -> None:
        if self.queue_manager is not None:
            for channel_id in self.guild_store.all_queue_panels():
                await self.queue_manager.refresh_panel(channel_id)

    def _require_scrim_channel(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or not isinstance(interaction.channel, discord.TextChannel):
            return False
        return self.guild_store.is_scrim_channel(interaction.guild.id, interaction.channel.id)

    def _make_queued_player(self, user: discord.User | discord.Member,
                            queue_rank: Rank | None = None) -> QueuedPlayer | None:
        profile = self.store.get(user.id)
        queue_rank = queue_rank or profile.rank
        if queue_rank is None:
            return None
        order = [Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A, Rank.X, Rank.S]
        if queue_rank == Rank.UNIVERSAL:
            return QueuedPlayer(
                user_id=user.id,
                display_name=user.display_name,
                rank=Rank.UNIVERSAL,
                scrim_mmr=profile.mmr_for_rank(Rank.UNIVERSAL),
            )
        if profile.rank is None:
            return None
        if (profile.rank not in order or queue_rank not in order
                or order.index(profile.rank) - order.index(queue_rank) not in (0, 1)):
            return None
        return QueuedPlayer(
            user_id=user.id,
            display_name=user.display_name,
            rank=queue_rank,
            scrim_mmr=profile.mmr_for_rank(queue_rank),
        )

    def _queue_rank_for_channel(self, guild: discord.Guild, channel_id: int, member) -> Rank | None:
        role_id = self.guild_store.get_channel_rank_link(guild.id, channel_id)
        if not isinstance(role_id, int):
            store = getattr(self, "store", None)
            return store.get(member.id).rank if store is not None else None
        for rank in Rank:
            if self.guild_store.get_rank_role(guild.id, rank) == role_id:
                return rank
        role = guild.get_role(role_id)
        if role and isinstance(role.name, str):
            if role.name.strip().upper() == Rank.UNIVERSAL.value:
                return Rank.UNIVERSAL
            label = re.search(r"\brank[\s_-]*([A-ESX])\b", role.name, re.IGNORECASE)
            if label:
                value = label.group(1).upper()
                return Rank.D if value == "E" else Rank(value)
        return None

    async def _apply_rank_role(self, member: discord.Member, rank: Rank | None) -> None:
        roles = self.guild_store.all_rank_roles(member.guild.id)
        remove_roles = []
        for role_id in roles.values():
            role = member.guild.get_role(role_id)
            if role and role in member.roles:
                remove_roles.append(role)

        add_role = None
        if rank is not None:
            role_id = self.guild_store.get_rank_role(member.guild.id, rank)
            add_role = member.guild.get_role(role_id) if role_id else None

        try:
            if remove_roles:
                await member.remove_roles(*remove_roles, reason="Rank updated")
            if add_role:
                await member.add_roles(add_role, reason=f"Assigned rank {rank.value}")
        except discord.Forbidden:
            pass

    async def update_player_discord_roles(self, guild: discord.Guild, member_id: int) -> str | None:
        """Check player MMR against rank role tiers and update roles.

        Returns a notification string if the player's rank role changed, or None.
        """
        if self.rank_roles_store is None:
            return None
        member = guild.get_member(member_id)
        if member is None:
            return None

        profile = self.store.get(member_id)
        mmr = profile.effective_mmr
        tier = self.rank_roles_store.find_tier(guild.id, mmr)
        tier_role_ids = self.rank_roles_store.all_tier_role_ids(guild.id)

        target_id = tier["role_id"] if tier else None
        to_remove = [r for r in member.roles if r.id in tier_role_ids and r.id != target_id]
        to_add = None
        tier_name = None

        if tier:
            role = guild.get_role(tier["role_id"])
            if role and role not in member.roles:
                to_add = role
            tier_name = tier["rank_name"]

        try:
            if to_remove:
                await member.remove_roles(*to_remove, reason="MMR rank role update")
            if to_add:
                await member.add_roles(to_add, reason=f"MMR {mmr} qualifies for {tier_name}")
        except discord.Forbidden:
            logger.warning("Could not update MMR roles for member %s", member_id)
            return f"Staff should check MMR roles for <@{member_id}>."

        if to_remove and not to_add:
            return f"Removed outdated MMR roles for <@{member_id}>."
        if to_add:
            return f"📈 <@{member_id}> automatically ranked as **{tier_name}**!"
        return None

    async def _notify_match_players(self, guild: discord.Guild, match: ActiveMatch) -> None:
        """DM each player a direct link to their new lobby voice channel."""
        if match.lobby_voice_id is None:
            return

        voice_url = f"https://discord.com/channels/{guild.id}/{match.lobby_voice_id}"
        embed = discord.Embed(
            title=f"Match Ready · #{match.match_number}",
            description=(
                "Your 6 Mans match is ready. Join the lobby voice channel now "
                "to complete the voice check and continue to team selection."
            ),
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Lobby voice", value=f"<#{match.lobby_voice_id}>", inline=False)

        for player in match.players:
            member = guild.get_member(player.user_id) or self.bot.get_user(player.user_id)
            if member is None:
                logger.info("Could not resolve player %s to DM about match %s", player.user_id, match.match_id)
                continue

            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    label="Join Match Voice",
                    style=discord.ButtonStyle.link,
                    url=voice_url,
                )
            )
            try:
                await member.send(embed=embed, view=view)
            except (discord.Forbidden, discord.HTTPException):
                logger.info("Could not DM player %s about ready match %s", player.user_id, match.match_id)

    async def _begin_lobby(self, channel: discord.TextChannel, players: list[QueuedPlayer]) -> None:
        guild = channel.guild
        match = ActiveMatch.new(
            channel.id,
            players,
            channel_prefix=sanitize_channel_name(channel.name),
            match_number=self.guild_store.next_match_number(guild.id, channel.id),
        )
        category = resolve_category(guild, channel, self.guild_store.get_scrim_category(guild.id))
        if self.queue_manager:
            self.queue_manager.begin_active_match(
                guild.id, match.match_id, channel.id, [player.user_id for player in players]
            )
        try:
            async with AsyncExitStack() as rollback:
                text_ch, lobby_vc = await create_lobby_channels(
                    guild, match, category, rollback,
                    on_channel_created=(
                        lambda channel_id: self.queue_manager.track_match_channel(match.match_id, channel_id)
                        if self.queue_manager else None
                    ),
                )
                match.text_channel_id = text_ch.id
                match.lobby_voice_id = lobby_vc.id
                match.voice_check_deadline_at = datetime.now(UTC) + timedelta(minutes=5)
                self._sync_voice_ready(guild, match)
                lobby_message = await send_to_allowed_channel(
                    text_ch, match.text_channel_id,
                    " ".join(f"<@{player.user_id}>" for player in players),
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                    embed=lobby_ready_embed(match), view=self._lobby_view(match),
                )
                if lobby_message is None:
                    raise RuntimeError("Private lobby message was blocked by the channel policy")
                match.lobby_message_id = lobby_message.id
                await self._notify_match_players(guild, match)
                try:
                    await send_to_allowed_channel(
                        channel, channel.id,
                        f"Match `{match.match_id}` is ready. Players, join <#{text_ch.id}> for voice check and voting.",
                    )
                except discord.HTTPException:
                    logger.exception("Could not link match %s in the queue", match.match_id)
                await self._maybe_start_team_selection(guild, match)
                if match.state == MatchState.LOBBY_WAIT:
                    self._timeout_tasks[match.match_id] = asyncio.create_task(self._lobby_timeout(guild, match.match_id))

                if self.queue_manager:
                    self.queue_manager.clear_queue_roster(channel.id)
                # Transfer ownership without yielding between queue removal and registration.
                self.channels.pop_all_players(channel.id)
                self.channels.store_match(match)
                rollback.pop_all()
        except BaseException:
            if self.queue_manager:
                self.queue_manager.clear_active_match(match.match_id)
            raise
        await self._sync_staff(guild, created=(lobby_vc,))

    async def _reject_opening(self, interaction: discord.Interaction, channel_id: int | None) -> bool:
        if channel_id not in self._opening:
            return False
        await interaction.response.send_message("Lobby setup is in progress. Try again shortly.", ephemeral=True)
        return True

    async def _open_queue(
        self, interaction: discord.Interaction, channel: discord.TextChannel, announcement: str | None = None
    ) -> None:
        players = self.channels.get_queue(channel.id).list_players()
        self._opening.add(channel.id)
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            if announcement:
                try:
                    await send_to_allowed_channel(channel, channel.id, announcement)
                except discord.HTTPException:
                    logger.exception("Could not announce the final join in %s", channel.id)
            await self._begin_lobby(channel, players)
            message = f"Started a match with {len(players)} players."
        except (discord.HTTPException, sqlite3.Error, RuntimeError):
            logger.exception("Lobby setup failed for queue %s", channel.id)
            message = "Lobby setup failed. Players are still queued. A queued player can press Join to retry."
            try:
                await send_to_allowed_channel(channel, channel.id, message)
            except discord.HTTPException:
                logger.exception("Failed to notify queue %s", channel.id)
        finally:
            self._opening.discard(channel.id)
        await self._refresh_panel(channel.id)
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)

    async def _cancel_waiting(self, guild, match, reason):
        await self._cancel_match(guild, match)
        queue = guild.get_channel(match.lobby_channel_id)
        if queue:
            try:
                await send_to_allowed_channel(
                    queue, match.lobby_channel_id, f"Match {match.match_id} cancelled without MMR changes. {reason}"
                )
            except discord.HTTPException:
                logger.exception("Could not announce cancellation of %s", match.match_id)

    async def handle_decline(self, interaction, match_id):
        match = self.channels.get_match(match_id)
        if not match or match.state != MatchState.LOBBY_WAIT or interaction.user.id not in match.all_player_ids:
            await interaction.response.send_message("Only a waiting player can decline.", ephemeral=True)
            return
        await interaction.response.defer()
        if match.state == MatchState.LOBBY_WAIT:
            if not self._record_reliability_event(
                interaction.guild.id,
                match.match_id,
                interaction.user.id,
                "declined_match",
                "Player explicitly declined the lobby.",
                actor_id=interaction.user.id,
            ):
                logger.info("Declined-match event already recorded or unavailable for %s", match.match_id)
            await self._cancel_waiting(interaction.guild, match, "A player declined the lobby.")

    async def _lobby_timeout(self, guild, match_id: str) -> None:
        match = self.channels.get_match(match_id)
        if not match or match.state != MatchState.LOBBY_WAIT:
            return
        deadline = asyncio.get_running_loop().time() + 300
        if match.voice_check_deadline_at is not None:
            deadline = asyncio.get_running_loop().time() + max(
                0, (match.voice_check_deadline_at - datetime.now(UTC)).total_seconds()
            )
        await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time() - 60))
        match = self.channels.get_match(match_id)
        if not match or match.state != MatchState.LOBBY_WAIT:
            return
        missing = self._sync_voice_ready(guild, match)
        text = guild.get_channel(match.text_channel_id)
        if missing and text:
            mentions = " ".join(f"<@{uid}>" for uid in missing)
            try:
                await send_to_allowed_channel(
                    text, match.text_channel_id, f"{mentions} Join <#{match.lobby_voice_id}> within one minute to confirm."
                )
            except discord.HTTPException:
                logger.exception("Failed to remind missing players")
        await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time()))
        if match.state == MatchState.LOBBY_WAIT:
            missing = self._sync_voice_ready(guild, match)
            for user_id in missing:
                if not self._record_reliability_event(
                    guild.id,
                    match.match_id,
                    user_id,
                    "missed_lobby",
                    "Player was absent from required voice at the lobby deadline.",
                ):
                    logger.info("Missed-lobby event already recorded or unavailable for %s/%s", match.match_id, user_id)
            await self._maybe_start_team_selection(guild, match)
            if match.state == MatchState.LOBBY_WAIT:
                reason = "Voice confirmation timed out." if not match.all_ready else "Could not post the team vote."
                await self._cancel_waiting(guild, match, reason)

    def _record_reliability_event(
        self,
        guild_id: int,
        match_id: str,
        player_id: int,
        event_type: str,
        reason: str,
        *,
        actor_id: int | None = None,
    ) -> bool:
        if self.queue_manager is None:
            return False
        try:
            return self.queue_manager.record_reliability_event(
                match_id, guild_id, player_id, event_type, reason, actor_id=actor_id
            )
        except (sqlite3.Error, ValueError):
            logger.exception("Could not record %s reliability event for player %s", event_type, player_id)
            return False

    async def _team_select_timeout(self, guild, match_id: str, view, message) -> None:
        await asyncio.sleep(max(0, view.deadline - time.time()))
        match = self.channels.get_match(match_id)
        if match and match.state == MatchState.TEAM_SELECT:
            async with view.vote_lock:
                if match.state != MatchState.TEAM_SELECT or self.channels.get_match(match_id) is not match:
                    return
                view.stop()
                try:
                    await message.edit(
                        content=None, embed=team_vote_embed(match, outcome="No majority · Teams randomized"), view=None
                    )
                except discord.HTTPException:
                    logger.exception("Could not close the team vote for %s", match_id)
        if match and match.state in (MatchState.CHOOSING, MatchState.DRAFTING):
            await asyncio.sleep(180)
        if match and match.state in (MatchState.TEAM_SELECT, MatchState.CHOOSING, MatchState.DRAFTING):
            from services.team_formation import fill_remaining_slots
            fill_remaining_slots(match)
            await self._finalize_teams_and_create_channels(guild, match)
        self._timeout_tasks.pop(match_id, None)

    def _sync_voice_ready(self, guild: discord.Guild, match: ActiveMatch) -> list[int]:
        if match.lobby_voice_id is None:
            match.ready_players = []
            return list(match.all_player_ids)

        lobby = guild.get_channel(match.lobby_voice_id)
        if not isinstance(lobby, discord.VoiceChannel):
            match.ready_players = []
            return list(match.all_player_ids)

        present = {m.id for m in lobby.members}
        match.ready_players = [uid for uid in match.all_player_ids if uid in present]
        return [uid for uid in match.all_player_ids if uid not in present]

    def _lobby_view(self, match: ActiveMatch) -> LobbyReadyView:
        ready = set(match.ready_players)
        missing = [player for player in match.players if player.user_id not in ready]
        return LobbyReadyView(self, match.match_id, missing)

    async def _refresh_lobby_status_message(
        self, guild: discord.Guild, match: ActiveMatch, *, close_controls: bool = False
    ) -> None:
        if not match.text_channel_id or not match.lobby_message_id:
            return
        channel = guild.get_channel(match.text_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        message = channel.get_partial_message(match.lobby_message_id)
        try:
            await message.edit(
                embed=lobby_ready_embed(match),
                view=None if close_controls else self._lobby_view(match),
            )
        except discord.HTTPException:
            logger.exception("Could not refresh voice check for match %s", match.match_id)

    async def _maybe_start_team_selection(self, guild: discord.Guild, match: ActiveMatch) -> bool:
        from views.match_views import TeamVoteView

        # A voice event, a refresh and the deadline can all observe the last arrival.
        async with match.selection_lock:
            if match.state != MatchState.LOBBY_WAIT or self._sync_voice_ready(guild, match):
                return False
            text_ch = guild.get_channel(match.text_channel_id)
            if not isinstance(text_ch, discord.TextChannel):
                return False
            view = TeamVoteView(self, match.match_id, match=match)
            try:
                message = await send_to_allowed_channel(
                    text_ch,
                    match.text_channel_id,
                    content=f"# ⏳ Team voting ends <t:{view.deadline}:R>",
                    embed=team_vote_embed(match, deadline=view.deadline),
                    view=view,
                )
                if message is None:
                    return False
            except discord.HTTPException:
                logger.exception("Could not send team selection for %s", match.match_id)
                return False

            if match.state != MatchState.LOBBY_WAIT or self._sync_voice_ready(guild, match):
                view.stop()
                try:
                    await message.delete()
                except discord.HTTPException:
                    logger.exception("Could not remove obsolete vote for %s", match.match_id)
                return False
            match.state = MatchState.TEAM_SELECT
            self._cancel_timeout(match.match_id)
            self._timeout_tasks[match.match_id] = asyncio.create_task(
                self._team_select_timeout(guild, match.match_id, view, message)
            )
            return True

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (not self.queue_manager or not isinstance(message.channel, discord.TextChannel)
                or message.guild is None or not self.guild_store.is_scrim_channel(message.guild.id, message.channel.id)):
            return
        # Ignore our own panels even if tracking the replacement failed.
        if message.author.id == self.bot.user.id and any(
            getattr(item, "custom_id", None) == f"scrim:queue:join:{message.channel.id}"
            for row in message.components for item in getattr(row, "children", ())
        ):
            return
        # Include bot announcements and results. Coalesce bursts before moving the panel.
        await asyncio.sleep(1)
        await self.queue_manager.refresh_panel(message.channel.id, after_message_id=message.id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        channel_ids = [ch.id for ch in (before.channel, after.channel) if ch is not None]
        for channel_id in channel_ids:
            match = self.channels.find_match_in_channel(channel_id)
            if match and match.state == MatchState.LOBBY_WAIT and member.id in match.all_player_ids:
                self._sync_voice_ready(member.guild, match)
                started = await self._maybe_start_team_selection(member.guild, match)
                await self._refresh_lobby_status_message(
                    member.guild, match, close_controls=started or match.state != MatchState.LOBBY_WAIT
                )
                break

    async def handle_lobby_ready(self, interaction: discord.Interaction, match_id: str) -> None:
        match = self.channels.get_match(match_id)
        if match is None or match.state != MatchState.LOBBY_WAIT or interaction.guild is None:
            await interaction.response.send_message("This lobby is no longer waiting.", ephemeral=True)
            return
        if interaction.user.id not in match.all_player_ids:
            await interaction.response.send_message("You are not in this match.", ephemeral=True)
            return

        started = await self._maybe_start_team_selection(interaction.guild, match)
        if started:
            await interaction.response.edit_message(embed=lobby_ready_embed(match), view=None)
            return

        await interaction.response.edit_message(embed=lobby_ready_embed(match), view=self._lobby_view(match))

    async def handle_ping_missing_players(self, interaction: discord.Interaction, match_id: str) -> None:
        match = self.channels.get_match(match_id)
        if match is None or match.state != MatchState.LOBBY_WAIT or interaction.guild is None:
            await interaction.response.send_message("This lobby is no longer waiting.", ephemeral=True)
            return

        missing = self._sync_voice_ready(interaction.guild, match)
        if not missing:
            started = await self._maybe_start_team_selection(interaction.guild, match)
            message = "Everyone is in voice. Team selection has started." if started else "Everyone is in voice."
            await interaction.response.send_message(message, ephemeral=True)
            return

        mentions = " ".join(f"<@{uid}>" for uid in missing)
        await interaction.response.send_message(f"{mentions} please join <#{match.lobby_voice_id}> for your 6-man lobby.")

    async def handle_ping_one_missing_player(self, interaction: discord.Interaction, match_id: str, user_id: int) -> None:
        match = self.channels.get_match(match_id)
        if match is None or match.state != MatchState.LOBBY_WAIT or interaction.guild is None:
            await interaction.response.send_message("This lobby is no longer waiting.", ephemeral=True)
            return

        missing = self._sync_voice_ready(interaction.guild, match)
        if user_id not in missing:
            await interaction.response.send_message(f"<@{user_id}> is already in lobby voice.", ephemeral=True)
            return

        await interaction.response.send_message(f"<@{user_id}> please join <#{match.lobby_voice_id}> for your 6-man lobby.")

    async def finish_selection(self, interaction, match, embed):
        self._cancel_timeout(match.match_id)
        match.state = MatchState.ACTIVE
        try:
            await interaction.response.edit_message(content=None, embed=embed, view=None)
        except discord.HTTPException:
            logger.exception("Failed to close team selection")
        await self._finalize_teams_and_create_channels(interaction.guild, match)

    def _queue_prefix(self, guild: discord.Guild, match: ActiveMatch) -> str:
        role_id = self.guild_store.get_channel_rank_link(guild.id, match.lobby_channel_id)
        if role_id:
            for rank in Rank:
                if self.guild_store.get_rank_role(guild.id, rank) == role_id:
                    return rank.value
            role = guild.get_role(role_id)
            if role:
                label = re.search(r"\brank[\s_-]*([A-ESX])\b", role.name, re.IGNORECASE)
                if label:
                    value = label.group(1).upper()
                    return "D" if value == "E" else value
                if role.name.strip().upper() in {rank.value for rank in Rank}:
                    value = role.name.strip().upper()
                    return "U" if value == Rank.UNIVERSAL.value else value
        label = re.search(r"(?:^|-)rank-?([a-esx])(?:-|$)", match.channel_prefix, re.IGNORECASE)
        if label:
            value = label.group(1).upper()
            return "D" if value == "E" else value
        ranks = {player.rank.value for player in match.players}
        if len(ranks) == 1:
            value = ranks.pop()
            return "U" if value == Rank.UNIVERSAL.value else value
        return "Q"

    def _reserve_match_code(self, guild: discord.Guild, match: ActiveMatch) -> None:
        # Keep selection and reservation synchronous across all queues on this bot.
        if match.private_match_name:
            return
        prefix = self._queue_prefix(guild, match)
        used = {
            int(code[1:])
            for other in self.channels.all_active_matches()
            for code in (other.private_match_name, other.private_match_password)
            if code and code.startswith(prefix) and len(code) == 5 and code[1:].isdecimal()
        }
        # Pick an index in the free numbers, then skip the occupied slots.
        number = secrets.randbelow(10_000 - len(used))
        for taken in sorted(used):
            if taken > number:
                break
            number += 1
        match.private_match_name = match.private_match_password = f"{prefix}{number:04d}"

    async def _finalize_teams_and_create_channels(self, guild: discord.Guild, match: ActiveMatch) -> None:
        match.state = MatchState.ACTIVE
        queue_ch = guild.get_channel(match.lobby_channel_id)
        category = None
        if isinstance(queue_ch, discord.TextChannel):
            category = resolve_category(guild, queue_ch, self.guild_store.get_scrim_category(guild.id))

        text_ch = guild.get_channel(match.text_channel_id)
        if not isinstance(text_ch, discord.TextChannel):
            await self._cancel_waiting(guild, match, "The match channel is missing.")
            return
        try:
            async with AsyncExitStack() as rollback:
                voice_orange, voice_blue = await create_team_voice_channels(
                    guild, match, category, rollback,
                    on_channel_created=(
                        lambda channel_id: self.queue_manager.track_match_channel(match.match_id, channel_id)
                        if self.queue_manager else None
                    ),
                )
                match.voice_orange_id = voice_orange.id
                match.voice_blue_id = voice_blue.id
                await self._sync_staff(guild, created=(voice_orange, voice_blue))
                await send_to_allowed_channel(text_ch, match.text_channel_id, embed=match_ready_embed(match))
                self._reserve_match_code(guild, match)
                await send_to_allowed_channel(text_ch, match.text_channel_id, embed=private_match_embed(match))
                view = WinnerVoteView(self, match.match_id)
                await send_to_allowed_channel(
                    text_ch,
                    match.text_channel_id,
                    embed=winner_vote_embed(match, self._votes_required(match)),
                    view=view,
                )
                rollback.pop_all()
        except discord.HTTPException:
            logger.exception("Could not open team channels for %s", match.match_id)
            match.voice_orange_id = match.voice_blue_id = None
            await self._cancel_waiting(guild, match, "Discord could not complete team setup.")
            return

        assigned = 0
        for team, destination in ((match.team_orange, voice_orange), (match.team_blue, voice_blue)):
            assigned += await move_team_to_voice(
                guild, {p.user_id for p in team}, destination, lobby_id=match.lobby_voice_id)

        if assigned < len(match.players):
            try:
                await send_to_allowed_channel(
                    text_ch,
                    match.text_channel_id,
                    f"Some players need to switch voice manually. Orange: <#{voice_orange.id}> "
                    f"Blue: <#{voice_blue.id}>. The lobby will stay open until the match ends.")
            except discord.HTTPException:
                logger.exception("Could not announce manual voice moves for %s", match.match_id)
        elif match.lobby_voice_id:
            lobby_vc = guild.get_channel(match.lobby_voice_id)
            if lobby_vc:
                try:
                    await lobby_vc.delete(reason="Teams formed")
                except discord.HTTPException:
                    logger.exception("Lobby cleanup will retry at match end")
                else:
                    match.lobby_voice_id = None

        match.state = MatchState.VOTING

    async def _cancel_match(self, guild: discord.Guild, match: ActiveMatch) -> None:
        self._cancel_timeout(match.match_id)
        match.state = MatchState.FINALIZING
        lobby_id = match.lobby_channel_id
        if self.queue_manager:
            try:
                self.queue_manager.finish_active_match(match.match_id)
            except sqlite3.Error:
                logger.exception("Could not mark cancelled match %s terminal", match.match_id)
        cleaned = await delete_scrim_channels(guild, match)
        if cleaned and self.queue_manager:
            try:
                self.queue_manager.clear_active_match(match.match_id)
            except sqlite3.Error:
                logger.exception("Could not clear cancelled match %s journal", match.match_id)
        self.channels.clear_match(match.match_id)
        match.state = MatchState.DONE
        await self._refresh_panel(lobby_id)

    def _record_result(self, guild, match, winner, pre_profiles, *, forced: bool = False):
        """Write through the shared ranking and history stores without yielding."""
        winners = match.team_orange if winner == TeamSide.ORANGE else match.team_blue
        losers = match.team_blue if winner == TeamSide.ORANGE else match.team_orange
        # Team balancing uses the queued snapshot; rating deltas/history use the
        # player's current rating in the specific queue tier.
        queued_mmr = {player.user_id: player.mmr for player in match.players}
        pre_mmr = {player.user_id: self.store.get(player.user_id).mmr_for_rank(player.rank)
                   for player in match.players}

        winner_ids = [p.user_id for p in winners]
        loser_ids = [p.user_id for p in losers]
        winner_avg = team_average_mmr(winner_ids, queued_mmr)
        loser_avg = team_average_mmr(loser_ids, queued_mmr)

        promotions: list[str] = []
        demotions: list[str] = []
        promoted_ids: set[int] = set()
        demoted_ids: set[int] = set()

        # Track deltas for match history
        player_records: list[dict] = []
        for player in winners:
            delta = calculate_mmr_delta(True, winner_avg, loser_avg)
            profile = self.store.record_game(player.user_id, won=True, mmr_delta=delta, queue_rank=player.rank)
            player_records.append({
                "user_id": player.user_id, "pre_mmr": pre_mmr[player.user_id],
                "delta": abs(profile.mmr_for_rank(player.rank) - pre_mmr[player.user_id]),
                "queue_rank": player.rank.value,
                "won": True, "pre_profile": pre_profiles[player.user_id],
            })
            promoted = self.store.try_auto_promote(player.user_id) if player.rank == profile.rank else None
            if promoted:
                promotions.append(f"<@{player.user_id}> \u2191 Rank {promoted.value}")
                promoted_ids.add(player.user_id)

        for player in losers:
            delta = calculate_mmr_delta(False, loser_avg, winner_avg)
            profile = self.store.record_game(player.user_id, won=False, mmr_delta=delta, queue_rank=player.rank)
            player_records.append({
                "user_id": player.user_id, "pre_mmr": pre_mmr[player.user_id],
                "delta": abs(profile.mmr_for_rank(player.rank) - pre_mmr[player.user_id]),
                "queue_rank": player.rank.value,
                "won": False, "pre_profile": pre_profiles[player.user_id],
            })
            demoted = self.store.try_auto_demote(player.user_id) if player.rank == profile.rank else None
            if demoted:
                demotions.append(f"<@{player.user_id}> \u2193 Rank {demoted.value}")
                demoted_ids.add(player.user_id)
            promoted = self.store.try_auto_promote(player.user_id) if player.rank == profile.rank else None
            if promoted:
                promotions.append(f"<@{player.user_id}> \u2191 Rank {promoted.value}")
                promoted_ids.add(player.user_id)

        trials: list[str] = []
        for player in match.players:
            profile = self.store.get(player.user_id)
            position = leaderboard_position(self.store, profile)
            if self.store.can_earn_trial(player.user_id, position):
                target_rank = next_rank(profile.rank) if profile.rank else None
                if target_rank:
                    trials.append(f"<@{player.user_id}> is eligible to start a Rank {target_rank.value} promotion trial with `/granttrial`.")

        # Snapshot names before players can leave the guild or change their profiles.
        roster_names = {p.user_id: p.display_name for p in match.players}
        for record in player_records:
            uid = record["user_id"]
            member = guild.get_member(uid)
            display = getattr(member, "display_name", None)
            record["discord_name"] = display if isinstance(display, str) and display.strip() else roster_names[uid]
            profile = self.store.get(uid)
            link = approved_tracker(profile)
            if link:
                record["rl_name"] = profile.rl_name
                record["tracker_url"] = link
            record["post_mmr"] = self.store.get(record["user_id"]).mmr_for_rank(Rank(record["queue_rank"]))
            record["delta"] = abs(record["post_mmr"] - record["pre_mmr"])
        self.match_history.add_result(MatchResult(
            season=self.store.active_season_key,
            match_id=match.match_id,
            guild_id=guild.id,
            channel_id=match.lobby_channel_id,
            winner_side=winner.value,
            orange_score=match.orange_score,
            blue_score=match.blue_score,
            players=player_records,
            game_winners=[side.value for side in match.game_winners],
            forced=forced,
            played_at=match.created_at.isoformat(),
            orange_team=[player.user_id for player in match.team_orange],
            blue_team=[player.user_id for player in match.team_blue],
            queue_wait_seconds={
                player.user_id: max(
                    0,
                    int((match.created_at - (
                        player.joined_at.replace(tzinfo=UTC)
                        if player.joined_at.tzinfo is None
                        else player.joined_at.astimezone(UTC)
                    )).total_seconds()),
                )
                for player in match.players
            },
        ))

        return pre_mmr, promotions, demotions, trials, promoted_ids | demoted_ids

    def _undo_failed_result(self, match_id, snapshots) -> bool:
        # Remove any completion record before restoring the first player.
        # After a crash, history presence distinguishes commit from rollback.
        try:
            self.match_history.rollback_result(match_id)
        except OSError:
            logger.exception("Could not restore history for %s", match_id)
            return False
        restored = True
        for uid, snapshot in snapshots.items():
            try:
                self.store.restore_snapshot(uid, snapshot)
            except OSError:
                logger.exception("Could not restore player %s for %s", uid, match_id)
                restored = False
        return restored

    async def _report_result_problem(self, guild, match, reason):
        message = f"Match {match.match_id}: {reason}"
        for cid in {match.text_channel_id, match.lobby_channel_id}:
            channel = guild.get_channel(cid) if cid else None
            if channel:
                try:
                    allowed_id = match.text_channel_id if cid == match.text_channel_id else match.lobby_channel_id
                    await send_to_allowed_channel(channel, allowed_id, message)
                except discord.HTTPException:
                    logger.exception("Could not report result problem in %s", cid)
        return message

    async def _finalize_match_winner(
        self,
        guild: discord.Guild,
        match: ActiveMatch,
        winner: TeamSide,
        *,
        forced: bool = False,
    ) -> str:
        if self.channels.get_match(match.match_id) is not match:
            return "This match is no longer active."
        if match.state == MatchState.SAVE_FAILED:
            return "Results locked pending manual reconciliation."
        if self.match_history.get_result(match.match_id) is not None:
            match.state = MatchState.DISPUTED
            return await self._report_result_problem(guild, match, "Result ID already recorded. Staff review required.")

        roster = match.team_orange + match.team_blue
        roster_ids = {p.user_id for p in roster}
        if (not roster or len(match.team_orange) != len(match.team_blue)
                or len(roster) != len(match.players) or len(roster_ids) != len(roster)
                or roster_ids != match.all_player_ids):
            match.state = MatchState.DISPUTED
            return await self._report_result_problem(guild, match, "Invalid teams. No stats recorded. Staff can cancel.")

        match.state = MatchState.FINALIZING
        snapshots = {p.user_id: self.store.snapshot(p.user_id) for p in match.players}
        entry = PendingResult(match.match_id, guild.id, match.lobby_channel_id,
                              winner.value, snapshots,
                              [channel_id for channel_id in match.all_channel_ids()
                               if channel_id != match.lobby_channel_id])
        try:
            self.match_history.begin_result(entry)
        except (OSError, ValueError):
            logger.exception("Could not reserve result %s", match.match_id)
            match.state = MatchState.DISPUTED
            return await self._report_result_problem(
                guild, match, "No stats applied. Staff should check storage and /recoverresult before retrying.")

        self.channels.result_locks.update(snapshots)
        saved = False
        try:
            pre_mmr, promotions, demotions, trials, changed_ranks = self._record_result(
                guild, match, winner, snapshots, forced=forced)
            saved = True
        except OSError:
            logger.exception("Saving match %s failed", match.match_id)
            if not self._undo_failed_result(match.match_id, snapshots):
                match.state = MatchState.SAVE_FAILED
                return await self._report_result_problem(
                    guild, match, "Recovery incomplete. Results locked. Staff should use /recoverresult.")
        try:
            self.match_history.release_result(match.match_id)
        except OSError:
            logger.exception("Could not release result %s", match.match_id)
            match.state = MatchState.SAVE_FAILED
            return await self._report_result_problem(
                guild, match, "Results locked. Staff should use /recoverresult.")
        self.channels.result_locks.difference_update(snapshots)
        if not saved:
            match.state = MatchState.DISPUTED
            return await self._report_result_problem(
                guild, match, "Stats restored. Staff can retry with /forceend after checking storage.")

        self._cancel_timeout(match.match_id)
        role_notifications = []
        try:
            result_embeds = build_match_results_embeds(guild, match, winner, self.store, pre_mmr)

            for player in match.players:
                uid = player.user_id
                try:
                    if uid in changed_ranks:
                        member = guild.get_member(uid)
                        if member:
                            await self._apply_rank_role(member, self.store.get(uid).rank)
                    note = await self.update_player_discord_roles(guild, uid)
                    if note:
                        role_notifications.append(note)
                except discord.HTTPException:
                    logger.exception("Role sync failed for %s in %s", uid, match.match_id)
                    role_notifications.append(f"Results saved. Staff should check roles for <@{uid}>.")
        finally:
            if self.queue_manager:
                try:
                    self.queue_manager.finish_active_match(match.match_id)
                except sqlite3.Error:
                    logger.exception("Could not mark completed match %s terminal", match.match_id)
            cleaned = await delete_scrim_channels(guild, match)
            if cleaned and self.queue_manager:
                try:
                    self.queue_manager.clear_active_match(match.match_id)
                except sqlite3.Error:
                    logger.exception("Could not clear completed match %s journal", match.match_id)
            self.channels.clear_match(match.match_id)
            match.state = MatchState.DONE

        lobby = guild.get_channel(match.lobby_channel_id)
        label = winner.value.title()
        summary = f"{label} wins{' (forced by admin)' if forced else ''}. Match {match.match_id} saved."
        fallback = f"{summary} See /matchhistory for player results."
        if not isinstance(lobby, discord.TextChannel):
            logger.warning("Result channel unavailable for %s", match.match_id)
            return fallback
        try:
            notices = []
            if promotions:
                notices.append("**Auto-promotions:**\n" + "\n".join(promotions))
            if demotions:
                notices.append("**Auto-demotions:**\n" + "\n".join(demotions))
            if trials:
                notices.append("**Promotion trials:**\n" + "\n".join(trials))
            if role_notifications:
                notices.append("\n".join(role_notifications))
            if notices:
                await send_to_allowed_channel(lobby, match.lobby_channel_id, "\n".join(notices))
            winners = match.team_orange if winner == TeamSide.ORANGE else match.team_blue
            mentions = " ".join(f"<@{player.user_id}>" for player in winners)
            prompt = (f"## Upload replays | Series `{match.match_id}`\n"
                      f"**Winning {label} team** {mentions}\n"
                      "**You're responsible for uploading the series replays.** "
                      "Upload **every game, including losses**, so a 3-1 is recorded as 3-1. "
                      "Only one player needs to upload the files. "
                      "Any series participant can help. Uploads are optional.")
            try:
                await send_to_allowed_channel(
                    lobby, match.lobby_channel_id, prompt, view=replay_view(match.match_id),
                    allowed_mentions=discord.AllowedMentions(
                        users=[discord.Object(id=p.user_id) for p in winners], roles=False, everyone=False))
            except discord.HTTPException:
                logger.exception("Could not post replay request for %s", match.match_id)

            try:
                await send_to_allowed_channel(lobby, match.lobby_channel_id, embeds=result_embeds)
            except discord.HTTPException:
                logger.exception("Could not publish result embed for %s", match.match_id)
                await send_to_allowed_channel(lobby, match.lobby_channel_id, fallback)
                return fallback
            return f"{summary} Results posted in the queue channel."
        except discord.HTTPException:
            logger.exception("Discord announcement failed after saving %s", match.match_id)
            return f"{fallback} Discord announcement incomplete."
        finally:
            await self._refresh_panel(match.lobby_channel_id)

    @staticmethod
    def _name_due(profile):
        return time.time() >= profile.rl_name_confirmed_at + timedelta(days=14).total_seconds()

    async def handle_queue_join(self, interaction: discord.Interaction, channel_id: int, *, confirmed=None) -> None:
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild is None:
            await interaction.response.send_message("Invalid queue channel.", ephemeral=True)
            return
        if not self.guild_store.is_scrim_channel(channel.guild.id, channel_id):
            await interaction.response.send_message("This channel is not enabled for 6-mans.", ephemeral=True)
            return

        profile = self.store.get(interaction.user.id)
        if profile.pending_tracker_url:
            await interaction.response.send_message(
                "Waiting for staff verification. Use /linktracker if the link changed.", ephemeral=True)
            return
        if not approved_tracker(profile):
            await interaction.response.send_message(
                "Use /linktracker and get staff approval before joining. Steam links need a 17-digit "
                "Steam ID. Epic players need their current in-game name.", ephemeral=True)
            return
        identity = (profile.tracker_url, profile.rl_name)
        due = self._name_due(profile)
        if due and confirmed != identity:
            name = discord.utils.escape_markdown(profile.rl_name or "Unknown")
            await interaction.response.send_message(
                f"Is **{name}** still your Rocket League name?",
                view=ConfirmName(self, interaction.user.id, channel_id, identity), ephemeral=True)
            return
        if due:
            try:
                self.store.confirm_rl_name(interaction.user.id)
            except OSError:
                await interaction.response.send_message("Could not save your name confirmation. Retry.", ephemeral=True)
                return

        queue_rank = self._queue_rank_for_channel(channel.guild, channel_id, interaction.user)
        player = self._make_queued_player(interaction.user, queue_rank)
        if player is None:
            await interaction.response.send_message(
                "You need a rank before joining. New players can use `/register`; otherwise ask staff for a rank check.",
                ephemeral=True,
            )
            return

        if await self._reject_opening(interaction, channel_id):
            return
        queue = self.channels.get_queue(channel_id)
        if queue.is_full() and queue.contains(player.user_id):
            await self._open_queue(interaction, channel)
            return
        ok, msg = self.channels.join(channel_id, player)
        if not ok:
            await interaction.response.send_message(msg, ephemeral=True)
            return
        if self.queue_manager:
            try:
                self.queue_manager.save_queue_roster(channel_id, queue.list_players())
            except sqlite3.Error:
                self.channels.leave(channel_id, player.user_id)
                await interaction.response.send_message("Queue storage is unavailable. Please try again shortly.", ephemeral=True)
                return

        if queue.is_full():
            await self._open_queue(
                interaction, channel,
                f"The queue is full ({len(queue)}/{queue.max_size}). Setting up your private match room now.",
            )
            return

        position = next(i for i, queued in enumerate(queue.list_players(), start=1) if queued.user_id == player.user_id)
        await interaction.response.send_message(
            f"✅ You joined — **#{position} of {queue.max_size}**.",
            ephemeral=True,
        )
        await self._refresh_panel(channel_id)

    async def handle_queue_leave(self, interaction: discord.Interaction, channel_id: int) -> None:
        if await self._reject_opening(interaction, channel_id):
            return
        queue = self.channels.get_queue(channel_id)
        queued = next((player for player in queue.list_players() if player.user_id == interaction.user.id), None)
        if queued is None:
            await interaction.response.send_message("You are not in this queue.", ephemeral=True)
            return
        remaining = [
            player for player in queue.list_players()
            if player.user_id != queued.user_id and not (queued.party_id is not None and player.party_id == queued.party_id)
        ]
        if self.queue_manager:
            try:
                self.queue_manager.save_queue_roster(channel_id, remaining)
            except sqlite3.Error:
                await interaction.response.send_message("Queue storage is unavailable. You are still queued; please retry.", ephemeral=True)
                return
        before_count = len(queue)
        removed = self.channels.leave(channel_id, interaction.user.id)
        if removed is None:
            await interaction.response.send_message("You are not in this queue.", ephemeral=True)
            return
        queue = self.channels.get_queue(channel_id)
        party_removed = before_count - len(queue)
        party_note = f" Your party left together ({party_removed} players)." if party_removed > 1 else ""
        await interaction.response.send_message(
            f"✅ You left the queue ({len(queue)}/{queue.max_size} players remain).{party_note}",
            ephemeral=True,
        )
        if self.queue_manager:
            await self.queue_manager.refresh_panel(channel_id)

    async def handle_register(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        profile = self.store.get(interaction.user.id)
        if profile.rank is not None:
            await interaction.response.send_message("You already have a rank assigned.", ephemeral=True)
            return

        self.store.set_rank(interaction.user.id, Rank.UNIVERSAL)
        await interaction.response.send_message(
            "\u2705 Registered for the **Universal** queue at 0 MMR. Every rank can play here; your other rank MMR stays separate.",
            ephemeral=True,
        )

    async def _require_match_player(self, interaction: discord.Interaction, match_id: str) -> ActiveMatch | None:
        match = self.channels.get_match(match_id)
        if match is None:
            await interaction.response.send_message("Match not found.", ephemeral=True)
            return None
        if interaction.user.id not in match.all_player_ids:
            await interaction.response.send_message("Only match players can do that.", ephemeral=True)
            return None
        return match

    async def handle_draft_pick(self, interaction: discord.Interaction, match_id: str, picked_id: int) -> None:
        match = self.channels.get_match(match_id)
        if match is None or match.state != MatchState.DRAFTING:
            await interaction.response.send_message("Draft is not active.", ephemeral=True)
            return
        picked = match.player_by_id(picked_id)
        if picked is None:
            await interaction.response.send_message("Player not found.", ephemeral=True)
            return
        err = draft_pick(match, interaction.user.id, picked)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        if match.draft_pool:
            await interaction.response.edit_message(embed=draft_embed(match), view=DraftPickView(self, match_id, match.draft_pool))
            return
        await self.finish_selection(interaction, match, draft_embed(match))

    @staticmethod
    def _votes_required(match):
        return max(len(match.players) // 2 + 1, min(GuildStore.WINNER_VOTES_REQUIRED, len(match.players)))

    def _record_moderation_action(self, guild_id: int, match_id: str, actor_id: int, action: str, reason: str) -> bool:
        if self.queue_manager is None:
            logger.error("Moderation action %s for %s has no shared audit store", action, match_id)
            return False
        try:
            self.queue_manager.record_moderation_action(match_id, guild_id, actor_id, action, reason)
            return True
        except (sqlite3.Error, ValueError):
            logger.exception("Could not record moderation action %s for %s", action, match_id)
            return False

    @app_commands.command(name="matchaudit", description="View the moderation audit for a match or queue (staff)")
    @app_commands.describe(match_id="Match ID, or queue-<channel_id> for staff queue edits")
    @app_commands.default_permissions(manage_guild=True)
    async def match_audit(self, interaction: discord.Interaction, match_id: str) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Match audits are only available in a server.", ephemeral=True)
            return
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can view match audit records.", ephemeral=True)
            return
        if self.queue_manager is None:
            await interaction.response.send_message("The shared audit store is unavailable.", ephemeral=True)
            return
        try:
            entries = self.queue_manager.moderation_actions(match_id.strip().lower(), interaction.guild.id)
        except sqlite3.Error:
            logger.exception("Could not read moderation audit for %s", match_id)
            await interaction.response.send_message("Could not read audit records. Check the bot data store.", ephemeral=True)
            return
        lines = [
            f"`{entry['created_at']}` · <@{entry['actor_id']}> · **{entry['action']}** — {entry['reason']}"
            for entry in entries
        ]
        await interaction.response.send_message(
            "\n".join(lines) if lines else "No moderation actions recorded for this match.", ephemeral=True
        )

    def _staff_overview_embed(self, guild: discord.Guild) -> discord.Embed:
        queue = self.channels.get_queue(self.config.bot_channel_id)
        now = datetime.now(UTC)
        queued = queue.list_players()
        active = [
            match for match in self.channels.all_active_matches()
            if match.lobby_channel_id == self.config.bot_channel_id
        ]
        embed = discord.Embed(
            title="Staff Overview",
            description=f"Live queue and match activity for <#{self.config.bot_channel_id}>.",
            color=discord.Color.blurple(),
        )
        queue_lines = []
        for index, player in enumerate(queued, start=1):
            joined_at = player.joined_at
            if joined_at.tzinfo is None:
                joined_at = joined_at.replace(tzinfo=UTC)
            wait = max(0, int((now - joined_at.astimezone(UTC)).total_seconds()))
            minutes, seconds = divmod(wait, 60)
            queue_lines.append(
                f"**#{index}** {player.display_name} · {player.rank.value} · "
                f"{player.scrim_mmr or 0:,} MMR · {minutes}m {seconds:02d}s"
            )
        embed.add_field(
            name=f"QUEUE · {len(queued)}/{queue.max_size}",
            value="\n".join(queue_lines) or "No players are waiting.",
            inline=False,
        )

        active_lines = [
            f"`{match.match_id}` · {match.state.value.replace('_', ' ').title()} · "
            f"{len(match.players)} players · "
            f"<#{match.text_channel_id}>" if match.text_channel_id else
            f"`{match.match_id}` · {match.state.value.replace('_', ' ').title()} · {len(match.players)} players"
            for match in active[:10]
        ]
        embed.add_field(
            name=f"ACTIVE MATCHES · {len(active)}",
            value="\n".join(active_lines) or "No active matches.",
            inline=False,
        )

        recent = [
            result for result in self.match_history.recent_results(50)
            if result.get("guild_id") == guild.id
        ][:5]
        result_lines = []
        for result in recent:
            score = (
                f" · {result.get('orange_score', 0)}–{result.get('blue_score', 0)}"
                if result.get("game_winners") else ""
            )
            played_at = result.get("played_at")
            date = ""
            if played_at:
                try:
                    parsed = datetime.fromisoformat(played_at)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    date = f" · <t:{int(parsed.timestamp())}:R>"
                except (TypeError, ValueError, OverflowError):
                    date = " · date unavailable"
            result_lines.append(
                f"`{result.get('match_id', '?')}` · {str(result.get('winner_side', '?')).title()} won"
                f"{score}{date}"
            )
        embed.add_field(
            name="RECENT RESULTS",
            value="\n".join(result_lines) or "No saved results for this server.",
            inline=False,
        )

        pending = [row for row in self.match_history.pending_results() if row.guild_id == guild.id]
        attention = [
            match for match in active
            if match.state in {MatchState.DISPUTED, MatchState.SAVE_FAILED}
        ]
        feedback_count = "Unavailable"
        reliability_text = "Unavailable"
        if self.queue_manager:
            try:
                feedback_count = str(self.queue_manager.unreviewed_feedback_count(guild.id))
                reliability = self.queue_manager.reliability_event_counts(guild.id)
                reliability_text = (
                    f"Missed lobbies: **{reliability['missed_lobby']}**\n"
                    f"Declined matches: **{reliability['declined_match']}**"
                )
            except sqlite3.Error:
                logger.exception("Could not read staff overview details for guild %s", guild.id)
        embed.add_field(
            name="NEEDS ATTENTION",
            value=(
                f"Unresolved result locks: **{len(pending)}**\n"
                f"Disputed or save-failed matches: **{len(attention)}**\n"
                f"Unreviewed feedback: **{feedback_count}**"
            ),
            inline=True,
        )
        embed.add_field(name="RELIABILITY EVENTS", value=reliability_text, inline=True)
        apply_branding(embed, "STAFF OPERATIONS")
        return embed

    @app_commands.command(name="staffoverview", description="View live queue and match operations (admin)")
    @app_commands.default_permissions(administrator=True)
    async def staff_overview(self, interaction: discord.Interaction) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can view the staff overview.", ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.response.send_message("The staff overview is only available in a server.", ephemeral=True)
            return
        view = StaffOverviewView(self)
        view.command_interaction = interaction
        await interaction.response.send_message(
            embed=self._staff_overview_embed(interaction.guild),
            view=view,
            ephemeral=True,
        )

    async def handle_staff_overview_refresh(self, interaction: discord.Interaction) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can refresh the staff overview.", ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.response.send_message("The staff overview is only available in a server.", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=self._staff_overview_embed(interaction.guild),
            view=StaffOverviewView(self),
        )

    @app_commands.command(name="queueanalytics", description="Review recorded queue waits and activity (admin)")
    @app_commands.default_permissions(administrator=True)
    async def queue_analytics(self, interaction: discord.Interaction) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can view queue analytics.", ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.response.send_message("Queue analytics are only available in a server.", ephemeral=True)
            return
        data = self.match_history.queue_analytics(interaction.guild.id)
        avg = data["average_wait_seconds"]
        if avg is None:
            average_text = "No recorded wait samples yet."
        else:
            minutes, seconds = divmod(round(avg), 60)
            average_text = f"**{minutes}m {seconds:02d}s** across {data['wait_samples']} player entries"
        busiest = data["busiest_hours_utc"]
        if busiest:
            busiest_text = ", ".join(f"{hour:02d}:00–{hour:02d}:59 UTC" for hour in busiest)
            busiest_text += f" ({data['hourly_matches'][busiest[0]]} match starts)"
        else:
            busiest_text = "Not enough recorded match dates yet."
        embed = discord.Embed(
            title="Queue Analytics",
            description=f"Based on this server’s latest **{data['retained_matches']}** retained results (up to 50).",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="AVERAGE QUEUE WAIT", value=average_text, inline=True)
        embed.add_field(
            name="MATCH ACTIVITY",
            value=f"**{data['retained_matches']}** recorded matches · **{data['dated_matches']}** with dates",
            inline=True,
        )
        embed.add_field(name="BUSIEST MATCH STARTS", value=busiest_text, inline=False)
        embed.set_footer(text="Times use UTC. Older matches without wait/date fields are excluded from those metrics.")
        apply_branding(embed, "QUEUE ANALYTICS")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="matchfeedback", description="Privately send feedback or an issue report for a match")
    @app_commands.describe(match_id="Completed match ID", category="Feedback type", details="What happened or could improve")
    @app_commands.choices(category=[
        app_commands.Choice(name="General feedback", value="feedback"),
        app_commands.Choice(name="Report an issue", value="issue"),
    ])
    async def match_feedback(
        self,
        interaction: discord.Interaction,
        match_id: str,
        category: app_commands.Choice[str],
        details: str,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Match feedback is only available in a server.", ephemeral=True)
            return
        normalized_id = match_id.strip().lower()
        result = self.match_history.get_result(normalized_id)
        if result is None or result.get("guild_id") != interaction.guild.id:
            await interaction.response.send_message("That completed match was not found in this server.", ephemeral=True)
            return
        if not any(int(row.get("user_id", -1)) == interaction.user.id for row in result.get("players", [])):
            await interaction.response.send_message("Only players in that match can send its feedback.", ephemeral=True)
            return
        details = details.strip()
        if not 10 <= len(details) <= 1000:
            await interaction.response.send_message("Please write between 10 and 1,000 characters.", ephemeral=True)
            return
        if self.queue_manager is None:
            await interaction.response.send_message("Feedback storage is unavailable. Please try again later.", ephemeral=True)
            return
        try:
            report_id = self.queue_manager.submit_match_feedback(
                normalized_id, interaction.guild.id, interaction.user.id, category.value, details
            )
        except (sqlite3.Error, ValueError):
            logger.exception("Could not save feedback for match %s", normalized_id)
            await interaction.response.send_message("Could not save that report. Please try again later.", ephemeral=True)
            return
        if report_id is None:
            await interaction.response.send_message(
                "You already sent this type of report for that match.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"Your private {category.name.lower()} was sent to staff as report **#{report_id}**.", ephemeral=True
        )

    @app_commands.command(name="feedbackreview", description="Review private match feedback reports (admin)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(report_id="Mark one report as reviewed; leave blank to list open reports")
    async def feedback_review(self, interaction: discord.Interaction, report_id: int | None = None) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can review feedback.", ephemeral=True)
            return
        if interaction.guild is None or self.queue_manager is None:
            await interaction.response.send_message("Feedback review is unavailable here.", ephemeral=True)
            return
        try:
            if report_id is not None:
                reviewed = self.queue_manager.review_match_feedback(
                    report_id, interaction.guild.id, interaction.user.id
                )
                await interaction.response.send_message(
                    f"Report #{report_id} marked reviewed and added to the match audit."
                    if reviewed else "That open report was not found in this server.",
                    ephemeral=True,
                )
                return
            reports = self.queue_manager.match_feedback_reports(interaction.guild.id, limit=10)
        except sqlite3.Error:
            logger.exception("Could not read or update match feedback")
            await interaction.response.send_message("Could not access feedback storage. Please retry later.", ephemeral=True)
            return
        embed = discord.Embed(
            title="Open Match Feedback",
            description="Private reports visible to staff only. Use `/feedbackreview report_id` to mark one reviewed.",
            color=discord.Color.blurple(),
        )
        for report in reports:
            body = report["message"][:760]
            embed.add_field(
                name=f"#{report['id']} · {report['category'].title()} · Match {report['match_id']}",
                value=f"From <@{report['player_id']}> · {report['created_at']}\n{body}",
                inline=False,
            )
        if not reports:
            embed.description = "No open reports."
        apply_branding(embed, "STAFF FEEDBACK")
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @app_commands.command(name="reliability", description="Review a player's recorded lobby reliability (admin)")
    @app_commands.default_permissions(administrator=True)
    async def reliability(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can review reliability events.", ephemeral=True)
            return
        if interaction.guild is None or self.queue_manager is None:
            await interaction.response.send_message("Reliability history is unavailable here.", ephemeral=True)
            return
        try:
            summary = self.queue_manager.reliability_summary(interaction.guild.id, player.id)
        except sqlite3.Error:
            logger.exception("Could not read reliability history for %s", player.id)
            await interaction.response.send_message("Could not read reliability history. Please try again later.", ephemeral=True)
            return
        lines = [
            f"`{event['match_id']}` · **{event['event_type'].replace('_', ' ').title()}** · "
            f"{event['created_at']} — {event['reason']}"
            for event in summary["events"]
        ]
        embed = discord.Embed(
            title=f"Match Reliability · {player.display_name}",
            description=(
                f"Missed lobby: **{summary['missed_lobby']}** · "
                f"Declined: **{summary['declined_match']}**\n"
                "Counts include explicitly declined lobbies and players absent at the recorded voice deadline."
            ),
            color=discord.Color.blurple(),
        )
        embed.add_field(name="RECENT EVENTS", value="\n".join(lines) or "No recorded events.", inline=False)
        apply_branding(embed, "STAFF RELIABILITY")
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    async def handle_dispute(self, interaction, match_id):
        match = self.channels.get_match(match_id)
        if not match or match.state != MatchState.VOTING or interaction.user.id not in match.all_player_ids:
            await interaction.response.send_message("Only participants can dispute an open vote.", ephemeral=True)
            return
        if not self._record_moderation_action(
            interaction.guild.id, match_id, interaction.user.id, "dispute", "Participant requested staff review"
        ):
            await interaction.response.send_message("Could not save the audit record. The dispute was not applied; notify staff.", ephemeral=True)
            return
        match.state = MatchState.DISPUTED
        match.disputed_by = interaction.user.id
        notice = (f"Match {match_id} disputed by <@{match.disputed_by}>. Voting paused. "
                  "Post evidence here. Staff can resolve or cancel with /forceend in this channel.")
        try:
            await interaction.response.edit_message(content=notice, view=None)
        except discord.HTTPException:
            logger.exception("Could not close disputed vote %s", match_id)
        lobby = interaction.guild.get_channel(match.lobby_channel_id)
        if lobby:
            moderator_role = interaction.guild.get_role(1331304923081605252)
            role_mention = moderator_role.mention if moderator_role else "<@&1331304923081605252>"
            await send_to_allowed_channel(
                lobby,
                match.lobby_channel_id,
                f"{role_mention} — Match {match_id} was disputed by <@{interaction.user.id}>. "
                f"Voting is paused; please review <#{match.text_channel_id}>.",
                allowed_mentions=discord.AllowedMentions(
                    roles=[discord.Object(id=1331304923081605252)],
                    users=False,
                    everyone=False,
                ),
            )

    async def handle_winner_vote(
        self,
        interaction: discord.Interaction,
        match_id: str,
        side: TeamSide,
    ) -> None:
        match = self.channels.get_match(match_id)
        if match is None or match.state != MatchState.VOTING:
            await interaction.response.send_message("Voting is not active for this match.", ephemeral=True)
            return
        if interaction.guild is None or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Match voting is only available in the match channel.", ephemeral=True)
            return
        if interaction.user.id not in match.all_player_ids:
            await interaction.response.send_message("Only players in this match can vote.", ephemeral=True)
            return
        async with match.selection_lock:
            if match.state != MatchState.VOTING:
                await interaction.response.send_message("Voting is not active for this match.", ephemeral=True)
                return
            match.winner_votes[interaction.user.id] = side
            required = self._votes_required(match)
            count = match.orange_vote_count() if side == TeamSide.ORANGE else match.blue_vote_count()
            winner = side if count >= required else None
            if winner is not None:
                match.state = MatchState.FINALIZING
            embed = winner_vote_embed(match, required)
            if winner is None:
                await interaction.response.edit_message(embed=embed, view=WinnerVoteView(self, match_id))
        if winner is None:
            await interaction.followup.send(
                f"Series vote set to {side.value.title()}. You can change it until confirmed.",
                ephemeral=True,
            )
            return

        try:
            await interaction.response.edit_message(embed=embed, view=None)
        except discord.HTTPException:
            logger.exception("Could not close result vote %s", match_id)
        await self._finalize_match_winner(interaction.guild, match, winner)

    @app_commands.command(name="commands", description="List bot commands available to you")
    async def commands_list(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(title="Command Guide", color=discord.Color.blurple())
        embed.add_field(
            name="PLAYER COMMANDS",
            value=(
                "`/rank` or `/profile` - rank, current/peak MMR, record and progression\n"
                "`/leaderboard` - rank leaderboard; includes seasonal MMR and win-rate sorts\n"
                "`/season [season]` - active or archived seasonal standings and recorded awards\n"
                "`/compare`, `/matchhistory`, `/matchups`, `/achievements` - player profile tools\n"
                "`/matchfeedback` - privately send feedback or report an issue after a match\n"
                "`/help` - quick start and topic-by-topic guide\n"
                "`/vote @player` - vote on an active promotion trial\n"
                "`/join` / `/leave` - queue controls\n"
                "`/queue` - repost the queue panel\n"
                "`/rules` - rank and promotion rules"
            ),
            inline=False,
        )
        if is_owner_or_admin(interaction):
            embed.add_field(
                name="STAFF COMMANDS",
                value=(
                    "`/rankcheck`, `/setrank`, `/assignrlcs`, `/removerank`, `/resetrankcheck`\n"
                    "`/granttrial @player` - start a qualified promotion trial\n"
                    "`/recoverresult` - inspect or reconcile interrupted result writes\n"
                    "`/autopromo @player` - manually promote a player\n"
                    "`/clearqueue`, `/forcequeueadd`, `/forcequeueremove`, `/forcestart`\n"
                    "`/forceend`, `/revertmatch`, `/matchaudit`, `/fixscrimaccess`\n"
                    "`/setup validate` - check bot permissions, channel, roles, and intents\n"
                    "`/staffoverview`, `/queueanalytics` - live queue/match status and recorded activity\n"
                    "`/feedbackreview`, `/reliability @player` - review player reports and observed lobby events\n"
                    "Queue edits are recorded; inspect them with `/matchaudit queue-<channel_id>`.\n"
                    "`/seasonreset <new season>` - manually archive and reset seasonal stats\n"
                    "`/setup queuepanel`, `/setup pingbutton`, `/setup rankrole`, `/setup removerankrole`, `/setup list`"
                ),
                inline=False,
            )
        apply_branding(embed, "COMMAND GUIDE")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="help", description="Open the player guide and quick-start steps")
    async def help(self, interaction: discord.Interaction) -> None:
        staff = is_owner_or_admin(interaction)
        view = HelpView(is_staff=staff, channel_id=interaction.channel_id)
        view.command_interaction = interaction
        await interaction.response.send_message(
            embed=help_embed("start", is_staff=staff),
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="rules", description="Show 6-man rank rules")
    async def rules(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="Rank & Match Rules",
            description=RANK_RULES_TEXT,
            color=discord.Color.gold(),
        )
        apply_branding(embed, "COMPETITIVE RULES")
        await interaction.response.send_message(embed=embed)

    def tracker_busy(self, uid: int) -> bool:
        return self.channels.user_in_active_match(uid) or self.channels.user_queued_channel(uid) is not None

    @staticmethod
    def _review_channel_ready(guild, channel) -> bool:
        if (not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id
                or channel.permissions_for(guild.default_role).view_channel):
            return False
        perms = channel.permissions_for(guild.me)
        return perms.view_channel and perms.send_messages and perms.embed_links

    def review_token(self, gid, uid):
        review = self.store.get(uid).tracker_review_id or ""
        return review.rsplit(":", 1)[1] if review.startswith(f"{gid}:") else None

    def tracker_wait(self, gid, uid):
        approved = self.store.get(uid).tracker_approved_at.get(str(gid))
        if approved is not None:
            until = approved + self.guild_store.tracker_cooldown(gid) * 60
            if until > time.time():
                return f"Your next rank check is available <t:{until}:R> (<t:{until}:f>)."
        return None

    def can_verify_tracker(self, interaction):
        if is_owner_or_admin(interaction):
            return True
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        role_id = self.guild_store.staff_role(interaction.guild.id)
        return bool(role_id and role_id != interaction.guild.id
                    and any(role.id == role_id for role in interaction.user.roles))

    def review_player(self, interaction, uid, token):
        guild = interaction.guild
        if not guild or not self.can_verify_tracker(interaction) or interaction.user.id == uid:
            return None
        _, staff = self.guild_store.tracker_channels(guild.id)
        if not staff or interaction.channel_id != staff or not self._review_channel_ready(guild, guild.get_channel(staff)):
            return None
        player = guild.get_member(uid)
        profile = self.store.get(uid)
        if (player and not player.bot and profile.pending_tracker_url
                and self.review_token(guild.id, uid) == token):
            return player
        return None

    async def submit_tracker(self, guild, uid: int, link: str, *, renamed=False, source_id=0) -> str:
        if self.tracker_busy(uid):
            return "Leave the queue or finish your match before updating Tracker."
        wait = self.tracker_wait(guild.id, uid)
        if wait:
            if renamed:
                # Persist the reported change so an older confirmation cannot bypass review.
                try:
                    self.store.submit_tracker(uid, link, guild_id=guild.id, source_id=source_id)
                except (OSError, ValueError):
                    return "Could not record the name change. Please contact staff."
                return wait + " Queuing paused. Submit your updated link then with /linktracker."
            return wait
        try:
            self.store.submit_tracker(uid, link, guild_id=guild.id, source_id=source_id)
        except ValueError as exc:
            return f"Use /linktracker with your full Rocket League Tracker profile URL. {exc}"
        except OSError:
            return "Could not save your Tracker. Please try again."
        _, staff_id = self.guild_store.tracker_channels(guild.id)
        if staff_id:
            channel = guild.get_channel(staff_id)
            url = self.store.get(uid).pending_tracker_url
            title = "Rocket League name change" if renamed else "Tracker submitted"
            notice = discord.Embed(
                title=title, color=discord.Color.gold(),
                description=f"<@{uid}> | [Tracker profile]({url})\n"
                            "Check account ownership and name, then approve with current ranked 2v2 MMR.")
            notice.set_footer(text=f"Review {uid} / {self.review_token(guild.id, uid)}")
            if self._review_channel_ready(guild, channel):
                try:
                    sent = await send_to_allowed_channel(
                        channel, staff_id, embed=notice, view=TrackerReview(self, url),
                        allowed_mentions=discord.AllowedMentions.none())
                    if sent is not None:
                        return "Tracker saved. Staff have been notified. Queuing is paused until verification."
                except discord.HTTPException:
                    logger.exception("Tracker review notification failed in guild %s", guild.id)
            return ("Tracker saved, but staff could not be notified. Contact an admin or resubmit "
                    "after staff fix the review channel. Queuing is paused until verification.")
        return ("Queue access paused for staff review. Use /linktracker if your URL changed. "
                "Ask staff to check your name and current 2v2 MMR with /verifytracker.")

    @commands.command(name="rankcheck")
    async def prefix_rankcheck(self, ctx, *, link: str = ""):
        if not self.bot.intents.message_content or not ctx.guild or not isinstance(ctx.channel, discord.TextChannel):
            return
        link_id, _ = self.guild_store.tracker_channels(ctx.guild.id)
        if ctx.channel.id == link_id or (not link_id and self.guild_store.is_scrim_channel(ctx.guild.id, ctx.channel.id)):
            await ctx.reply(await self.submit_tracker(ctx.guild, ctx.author.id, link, source_id=ctx.channel.id), mention_author=False)

    @app_commands.command(name="linktracker", description="Submit your RL Tracker for staff review. Pauses queuing until verified.")
    async def linktracker(self, interaction: discord.Interaction, link: str):
        await interaction.response.defer(ephemeral=True)
        message = await self.submit_tracker(interaction.guild, interaction.user.id, link, source_id=interaction.channel_id)
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.command(name="verifytracker", description="Confirm ownership, current RL name and ranked doubles MMR (staff)")
    async def verifytracker(self, interaction: discord.Interaction, player: discord.Member,
                            link: str, name: str, doubles_mmr: app_commands.Range[int, 0, 3000]):
        await self.approve_tracker(interaction, player, link, name, doubles_mmr)

    async def approve_tracker(self, interaction, player, link, name, doubles_mmr, *, review_message=None):
        if interaction.user.id == player.id:
            await interaction.response.send_message("Another staff member must verify your Tracker.", ephemeral=True)
            return
        if not self.can_verify_tracker(interaction) or player.bot:
            await interaction.response.send_message("Only authorised staff can verify human players.", ephemeral=True)
            return
        if self.tracker_busy(player.id):
            await interaction.response.send_message("Wait until the player is out of queue and match.", ephemeral=True)
            return
        wait = self.tracker_wait(interaction.guild.id, player.id)
        if wait:
            await interaction.response.send_message(wait.replace("Your next", "This player's next"), ephemeral=True)
            return
        try:
            profile = self.store.verify_tracker(player.id, link, name, doubles_mmr, interaction.user.id,
                                                guild_id=interaction.guild.id)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except (OSError, sqlite3.Error):
            await interaction.response.send_message("Could not save verification. Retry.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        rank = profile.rank.value if profile.rank else "unassigned"
        result = f"Tracker verified for <@{player.id}>. 6 Mans rank {rank}."
        if review_message:
            approved = discord.Embed(
                title="Tracker approved", color=discord.Color.green(),
                description=f"<@{player.id}> | [Tracker]({profile.tracker_url})\n"
                            f"{discord.utils.escape_markdown(profile.rl_name)} | 2v2 {doubles_mmr} MMR | Rank {rank}\n"
                            f"Approved by <@{interaction.user.id}>")
            try:
                await review_message.edit(embed=approved, view=None, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                result += " The review message could not be updated."
        if profile.rank:
            try:
                await self._apply_rank_role(player, profile.rank)
            except discord.HTTPException:
                result += " Check the player's Discord role."
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="rankcheck", description="Rank check a player (admin)")
    @app_commands.describe(player="Player to rank check", mmr="Their Rocket League MMR")
    @app_commands.default_permissions(administrator=True)
    async def rankcheck(self, interaction: discord.Interaction, player: discord.Member, mmr: app_commands.Range[int, 0, 3000]) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can rank check.", ephemeral=True)
            return
        wait = self.tracker_wait(interaction.guild.id, player.id)
        if wait:
            await interaction.response.send_message(wait.replace("Your next", "This player's next"), ephemeral=True)
            return
        profile = self.store.get(player.id)
        if profile.pending_tracker_url:
            await interaction.response.send_message("Approve the pending Tracker submission first.", ephemeral=True)
            return
        if profile.rank_checked:
            await interaction.response.send_message("That player has already been rank checked. Use `/resetrankcheck` first.", ephemeral=True)
            return
        rank = mmr_to_rank(mmr)
        self.store.rank_check(player.id, mmr, rank)
        await self._apply_rank_role(player, rank)
        await interaction.response.send_message(f"Rank check complete for <@{player.id}>: {mmr} MMR -> Rank {rank.value}.")

    @app_commands.command(name="rank", description="Check your rank, MMR, and stats")
    async def rank(self, interaction: discord.Interaction, player: discord.Member | None = None) -> None:
        target = player or interaction.user
        profile = self.store.get(target.id)
        if profile.rank is None:
            await interaction.response.send_message("No rank assigned yet.", ephemeral=True)
            return
        pos = leaderboard_position(self.store, profile)
        status = check_promotion_status(self.store, profile)
        await interaction.response.send_message(embed=rank_card_embed(target, profile, pos, status), ephemeral=True)

    @app_commands.command(name="profile", description="Show a player's competitive profile")
    async def profile(self, interaction: discord.Interaction, player: discord.Member | None = None) -> None:
        target = player or interaction.user
        profile = self.store.get(target.id)
        if profile.rank is None:
            message = "No rank assigned yet."
            if profile.pending_tracker_url:
                message += f" Awaiting staff review of <{profile.pending_tracker_url}>."
            elif profile.tracker_url:
                message += f" Linked Tracker <{profile.tracker_url}>."
            await interaction.response.send_message(message, ephemeral=True)
            return
        position = leaderboard_position(self.store, profile)
        status = check_promotion_status(self.store, profile)
        await interaction.response.send_message(embed=rank_card_embed(target, profile, position, status), ephemeral=True)

    @app_commands.command(name="compare", description="Compare your competitive stats with another player")
    async def compare(self, interaction: discord.Interaction, player: discord.Member) -> None:
        left = self.store.get(interaction.user.id)
        right = self.store.get(player.id)

        def summary(profile) -> str:
            rate = profile.career_wins / profile.career_games * 100 if profile.career_games else 0.0
            games, wins, losses, delta = season_values(profile)
            rank = profile.rank.value if profile.rank else "Unranked"
            return (
                f"**Rank:** {rank}\n**MMR:** {profile.effective_mmr} (peak {profile.peak_mmr})\n"
                f"**Career:** {profile.career_wins}-{profile.career_losses} ({rate:.1f}%) / {profile.career_games} games\n"
                f"**This season:** {wins}-{losses}, {delta:+d} MMR / {games} games\n"
                f"**Current rank record:** {profile.wins}-{profile.losses}"
            )

        embed = discord.Embed(title="Head-to-Head Comparison", color=discord.Color.blurple())
        embed.add_field(name=f"YOU  ·  {interaction.user.display_name}", value=summary(left), inline=True)
        embed.add_field(name=f"OPPONENT  ·  {player.display_name}", value=summary(right), inline=True)
        apply_branding(embed, "PLAYER COMPARISON")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="season", description="Show seasonal standings and recorded awards")
    @app_commands.describe(season="Optional saved season key; defaults to the currently active season")
    async def season(self, interaction: discord.Interaction, season: str | None = None) -> None:
        season_key = season or self.store.active_season_key
        if not is_season_key(season_key):
            await interaction.response.send_message(
                "Use a season key like `2026-Q4`.", ephemeral=True
            )
            return
        try:
            rows = season_standings(self.store.all_profiles(), season_key)
        except OSError:
            logger.exception("Could not prepare season report for %s", season_key)
            await interaction.response.send_message(
                "Season data could not be saved. Please try again or ask staff to check bot storage.",
                ephemeral=True,
            )
            return
        if not rows:
            await interaction.response.send_message(
                f"No recorded season totals for **{season_key}** yet. Standings require five matches.",
                ephemeral=True,
            )
            return

        is_current = season_key == self.store.active_season_key
        state = "Season to date" if is_current else "Archived season"
        embed = discord.Embed(
            title=f"Season {season_key} · {state}",
            description="Standings require five recorded matches. Awards are calculated from saved season stats.",
            color=discord.Color.blurple(),
        )
        standings_text = "\n".join(
            f"**{index}.** <@{row['user_id']}> · Rank {row['rank'] or '—'} · "
            f"**{row['final_mmr']:,} MMR** · {row['wins']}–{row['losses']} · {row['win_rate']:.1f}%"
            for index, row in enumerate(rows[:10], start=1)
        )
        embed.add_field(name="SEASON STANDINGS", value=standings_text, inline=False)
        awards = season_awards(rows)
        award_labels = (
            ("top_mmr", "TOP SEASON MMR"),
            ("most_wins", "MOST WINS"),
            ("best_win_rate", "BEST WIN RATE"),
            ("most_improved", "MOST IMPROVED"),
        )
        for key, label in award_labels:
            leaders = awards[key]
            if not leaders:
                value = "No qualifying result."
            else:
                value = "\n".join(
                    f"<@{row['user_id']}> · "
                    + (f"{row['final_mmr']:,} MMR" if key == "top_mmr" else
                       f"{row['wins']} wins" if key == "most_wins" else
                       f"{row['win_rate']:.1f}% in {row['games']} matches" if key == "best_win_rate" else
                       f"{row['mmr_delta']:+,} MMR")
                    for row in leaders
                )
            embed.add_field(name=label, value=value, inline=True)
        apply_branding(embed, "SEASONAL COMPETITION")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="seasonreset", description="Manually archive the current season and start another (admin)")
    @app_commands.describe(season_key="New unique season name, for example Season-2 or 2027-Q1")
    @app_commands.default_permissions(administrator=True)
    async def seasonreset(self, interaction: discord.Interaction, season_key: str) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can start a new season.", ephemeral=True)
            return
        try:
            player_count = self.store.start_new_season(season_key)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except OSError:
            logger.exception("Could not save manual season reset to %s", season_key)
            await interaction.response.send_message(
                "The season could not be saved. No reset was confirmed; check bot storage and try again.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"Season **{self.store.active_season_key}** is now active. Archived the previous totals and reset season stats for {player_count} saved players. Career stats and MMR were preserved.",
            ephemeral=True,
        )

    @app_commands.command(name="matchhistory", description="Show a player's recent match results")
    async def matchhistory(self, interaction: discord.Interaction, player: discord.Member | None = None) -> None:
        target = player or interaction.user
        results = self.match_history.player_results(target.id, limit=5)
        if not results:
            await interaction.response.send_message(f"No recent match history found for {target.mention}.", ephemeral=True)
            return
        embed = discord.Embed(
            title=f"Recent Matches  ·  {target.display_name}",
            description="Latest recorded results. Older records may not include dates, lineups, or game scores.",
            color=discord.Color.blurple(),
        )
        for result in results:
            entry = next((
                p for p in result.get("players", []) if int(p.get("user_id", -1)) == target.id
            ), None)
            if entry is None:
                continue
            outcome = "W" if entry.get("won") else "L"
            pre_mmr = int(entry.get("pre_mmr", 0))
            legacy_delta = int(entry.get("delta", 0)) * (1 if entry.get("won") else -1)
            post_mmr = int(entry.get("post_mmr", pre_mmr + legacy_delta))
            delta = post_mmr - pre_mmr
            played_at = result.get("played_at")
            if played_at:
                try:
                    played = datetime.fromisoformat(played_at)
                    if played.tzinfo is None:
                        played = played.replace(tzinfo=UTC)
                    date_text = f"<t:{int(played.timestamp())}:D>"
                except (TypeError, ValueError, OverflowError):
                    date_text = "Date unavailable"
            else:
                date_text = "Date not recorded"
            orange = " ".join(f"<@{int(uid)}>" for uid in result.get("orange_team", []))
            blue = " ".join(f"<@{int(uid)}>" for uid in result.get("blue_team", []))
            if orange and blue:
                lineups = f"**Orange:** {orange}\n**Blue:** {blue}"
            else:
                lineups = "Team lineups were not recorded for this match."
            score = (
                f"{int(result.get('orange_score', 0))}–{int(result.get('blue_score', 0))}"
                if result.get("game_winners") else "Not recorded"
            )
            embed.add_field(
                name=f"{date_text} · {outcome} · {result.get('winner_side', '?').title()} won",
                value=(
                    f"Match `{result.get('match_id', '?')}` · Series **{score}**\n"
                    f"MMR **{pre_mmr:,} → {post_mmr:,}** ({delta:+,})\n{lineups}"
                ),
                inline=False,
            )
        apply_branding(embed, "MATCH HISTORY")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="matchups", description="See recorded teammate and opponent results")
    async def matchups(self, interaction: discord.Interaction, player: discord.Member | None = None) -> None:
        target = player or interaction.user
        insights = self.match_history.player_pair_insights(target.id, min_games=3)

        def rows(key: str) -> str:
            entries = insights[key]
            if not entries:
                return "Not enough recorded games (3 minimum)."
            return "\n".join(
                f"<@{entry['user_id']}> · {entry['games']} games · "
                f"{entry['wins']}W–{entry['losses']}L · {entry['win_rate']:.1f}%"
                for entry in entries
            )

        embed = discord.Embed(
            title=f"Matchup Insights · {target.display_name}",
            description="Based only on saved match results with recorded team lineups; ties are shown together.",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="MOST WINS WITH", value=rows("wins_with"), inline=True)
        embed.add_field(name="MOST LOSSES WITH", value=rows("losses_with"), inline=True)
        embed.add_field(name="MOST WINS AGAINST", value=rows("wins_against"), inline=True)
        embed.add_field(name="MOST LOSSES AGAINST", value=rows("losses_against"), inline=True)
        apply_branding(embed, "MATCHUP INSIGHTS")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="achievements", description="Show a player's unlocked achievements")
    async def achievements(self, interaction: discord.Interaction, player: discord.Member | None = None) -> None:
        target = player or interaction.user
        pair_stats = self.match_history.player_pair_stats(target.id, min_games=5)
        earned = unlocked_achievements(self.store.get(target.id), pair_stats)
        description = "\n".join(f"🏅 **{item.name}** — {item.description}" for item in earned) or "No achievements unlocked yet. Play matches to get started."
        embed = discord.Embed(
            title=f"Achievements  ·  {target.display_name}",
            description=description,
            color=discord.Color.gold(),
        )
        apply_branding(embed, "PLAYER MILESTONES")
        await interaction.response.send_message(
            embed=embed,
            ephemeral=True,
        )

    @app_commands.command(name="granttrial", description="Start an eligible player's next-rank promotion trial (admin)")
    @app_commands.default_permissions(administrator=True)
    async def granttrial(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can grant promotion trials.", ephemeral=True)
            return
        profile = self.store.get(player.id)
        position = leaderboard_position(self.store, profile)
        if not self.store.can_earn_trial(player.id, position):
            await interaction.response.send_message("That player does not meet the promotion trial requirements.", ephemeral=True)
            return
        target_rank = self.store.grant_trial(player.id)
        if target_rank is None:
            await interaction.response.send_message("That player cannot advance to another rank.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"{player.mention} started a promotion trial for Rank {target_rank.value}. "
            f"Three players in Rank {profile.rank.value} must vote with `/vote`."
        )

    @app_commands.command(name="vote", description="Vote to promote a player on trial")
    async def vote(self, interaction: discord.Interaction, player: discord.Member) -> None:
        accepted, message = self.store.cast_trial_vote(player.id, interaction.user.id)
        if accepted and message == "Promotion trial passed.":
            profile = self.store.get(player.id)
            await self._apply_rank_role(player, profile.rank)
            if interaction.guild:
                await self.update_player_discord_roles(interaction.guild, player.id)
            message = f"Promotion trial passed. {player.mention} is now Rank {profile.rank.value}."
        await interaction.response.send_message(message, ephemeral=True)



    @app_commands.command(name="autopromo", description="[ADMIN] Force-promote a player to the next rank")
    @app_commands.describe(player="Player to promote")
    @app_commands.default_permissions(administrator=True)
    async def autopromo(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can use this.", ephemeral=True)
            return

        profile = self.store.get(player.id)
        if profile.rank is None:
            await interaction.response.send_message("No rank assigned yet.", ephemeral=True)
            return

        nxt = next_rank(profile.rank)
        if nxt is None:
            await interaction.response.send_message(f"{player.mention} is already at the highest rank.", ephemeral=True)
            return

        self.store.promote(player.id, nxt)
        await self._apply_rank_role(player, nxt)
        if interaction.guild:
            await self.update_player_discord_roles(interaction.guild, player.id)

        await interaction.response.send_message(
            f"\U0001f4c8 <@{player.id}> promoted to **Rank {nxt.value}** at **{self.store.get(player.id).effective_mmr} MMR**."
        )

    @app_commands.command(name="autodemo", description="[ADMIN] Force-demote a player to the previous rank")
    @app_commands.describe(player="Player to demote")
    @app_commands.default_permissions(administrator=True)
    async def autodemo(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can use this.", ephemeral=True)
            return

        profile = self.store.get(player.id)
        if profile.rank is None:
            await interaction.response.send_message("No rank assigned yet.", ephemeral=True)
            return

        prv = prev_rank(profile.rank)
        if prv is None:
            await interaction.response.send_message(f"{player.mention} is already at the lowest rank.", ephemeral=True)
            return

        self.store.demote(player.id, prv)
        await self._apply_rank_role(player, prv)
        if interaction.guild:
            await self.update_player_discord_roles(interaction.guild, player.id)

        await interaction.response.send_message(
            f"\U0001f4c9 <@{player.id}> demoted to **Rank {prv.value}** at **{self.store.get(player.id).effective_mmr} MMR**."
        )

    @app_commands.command(name="setmmr", description="[ADMIN] Set a player's MMR directly")
    @app_commands.describe(player="Player to update", mmr="New MMR value")
    @app_commands.default_permissions(administrator=True)
    async def setmmr(self, interaction: discord.Interaction, player: discord.Member, mmr: app_commands.Range[int, 0, 3000]) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can set MMR.", ephemeral=True)
            return
        profile = self.store.get(player.id)
        if profile.rank is None:
            # register them first with a default rank
            self.store.set_rank(player.id, mmr_to_rank(mmr))
            profile = self.store.get(player.id)
        self.store.set_mmr(player.id, mmr)
        profile = self.store.get(player.id)
        old_rank = profile.rank
        new_rank = old_rank if old_rank in {Rank.S, Rank.X, Rank.UNIVERSAL} else mmr_to_rank(mmr)
        if new_rank != old_rank:
            profile = self.store.set_rank(player.id, new_rank)
        self.store._save()

        if isinstance(player, discord.Member):
            await self._apply_rank_role(player, new_rank)
        if interaction.guild:
            await self.update_player_discord_roles(interaction.guild, player.id)

        rank_msg = f"\nRank: {new_rank.value}" if new_rank != old_rank else ""
        await interaction.response.send_message(
            f"<@{player.id}> MMR set to **{mmr}**.{rank_msg}", ephemeral=True
        )

    @app_commands.command(name="adjustmmr", description="[ADMIN] Add or remove MMR from a player (revert a match outcome)")
    @app_commands.describe(player="Player to adjust", amount="MMR change (positive to add, negative to subtract)")
    @app_commands.default_permissions(administrator=True)
    async def adjustmmr(
        self, interaction: discord.Interaction,
        player: discord.Member,
        amount: app_commands.Range[int, -50, 50],
    ) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can adjust MMR.", ephemeral=True)
            return
        profile = self.store.get(player.id)
        if profile.rank is None:
            await interaction.response.send_message("This player has no rank yet.", ephemeral=True)
            return
        self.store.adjust_mmr(player.id, amount)
        profile = self.store.get(player.id)
        old_rank = profile.rank
        new_rank = old_rank if old_rank in {Rank.S, Rank.X, Rank.UNIVERSAL} else mmr_to_rank(profile.effective_mmr)
        if new_rank != old_rank:
            profile = self.store.set_rank(player.id, new_rank)
        self.store._save()

        if isinstance(player, discord.Member):
            await self._apply_rank_role(player, new_rank)
        if interaction.guild:
            await self.update_player_discord_roles(interaction.guild, player.id)

        direction = f"+{amount}" if amount >= 0 else str(amount)
        rank_msg = f" -> Rank {new_rank.value}" if new_rank != old_rank else ""
        await interaction.response.send_message(
            f"Adjusted <@{player.id}> by **{direction} MMR** (now {profile.effective_mmr}){rank_msg}.",
            ephemeral=True,
        )

    @app_commands.command(name="recoverresult", description="Inspect locked results or reconcile one after a storage failure")
    @app_commands.default_permissions(administrator=True)
    @app_commands.choices(action=[
        app_commands.Choice(name="Keep recorded result without awarding again", value="keep"),
        app_commands.Choice(name="Void incomplete result and restore pre-match profiles", value="void"),
    ])
    async def recover_result(self, interaction: discord.Interaction, match_id: str | None = None,
                             action: app_commands.Choice[str] | None = None) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only server admins can reconcile results.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        pending = {e.match_id: e for e in self.match_history.pending_results() if e.guild_id == guild.id}
        if not match_id:
            lines = [f"`{mid}` in <#{entry.channel_id}> ({len(entry.snapshots)} players)"
                     for mid, entry in list(pending.items())[:20]]
            await interaction.followup.send("\n".join(lines) or "No locked results in this server.", ephemeral=True)
            return
        mid = match_id.strip().lower()
        entry = pending.get(mid)
        if not entry:
            await interaction.followup.send("No matching lock in this server.", ephemeral=True)
            return
        result = self.match_history.get_result(mid)
        try:
            persisted = self.match_history.persisted_result(mid)
        except (OSError, ValueError):
            await interaction.followup.send("Cannot verify stored history. Lock retained.", ephemeral=True)
            return
        if result != persisted:
            await interaction.followup.send("Stored history changed. Lock retained. Check storage and restart.", ephemeral=True)
            return
        if result is not None and (
                result.get("guild_id") != guild.id or result.get("channel_id") != entry.channel_id
                or result.get("winner_side") != entry.winner
                or {p["user_id"] for p in result["players"]} != entry.snapshots.keys()
                or self.match_history.has_later_player_results(mid)):
            await interaction.followup.send("Conflicting history. Lock retained for manual review.", ephemeral=True)
            return
        required = "keep" if result is not None else "void"
        if not action or action.value != required:
            roster = " ".join(f"<@{uid}>" for uid in entry.snapshots)
            explanation = ("History exists. Keep releases the lock without awarding again." if result else
                           "No completed result. Void restores pre-match profiles, replacing any later manual edits.")
            await interaction.followup.send(
                f"Match {mid} in <#{entry.channel_id}>. Reported winner {entry.winner}. {roster}\n"
                f"{explanation} Verify these players before using /recoverresult with action {required}.",
                ephemeral=True)
            return

        # No await between checking the lock and committing the decision. If
        # interrupted, repeating snapshot restoration never awards another game.
        try:
            if required == "void":
                for uid, snapshot in entry.snapshots.items():
                    self.store.restore_snapshot(uid, snapshot)
            self.match_history.release_result(mid)
        except OSError:
            logger.exception("Recovery failed for %s", mid)
            await interaction.followup.send("Storage error. Lock retained. Repair storage before retrying.", ephemeral=True)
            return

        self.channels.result_locks.difference_update(entry.snapshots)
        active = self.channels.clear_match(mid)
        if active:
            active.state = MatchState.DONE
        logger.info("Reconciled match %s in %s by %s, action %s", mid, guild.id, interaction.user.id, required)
        outcome = "Kept the recorded result." if result else "Voided the match and restored pre-match profiles."
        await interaction.followup.send(f"{mid} unlocked. {outcome} No new awards.", ephemeral=True)
        for cid in entry.channels:
            channel = guild.get_channel(cid)
            if isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
                try:
                    await channel.delete(reason=f"Reconciled scrim {mid}")
                except discord.HTTPException:
                    logger.exception("Could not clean up recovered channel %s", cid)
        await self._refresh_panel(entry.channel_id)

    @app_commands.command(name="revertmatch", description="[ADMIN] Revert a match result and restore pre-match MMR")
    @app_commands.describe(
        match_id="Match ID to revert (find it in match results)",
        reason="Why this result is being reverted",
    )
    @app_commands.default_permissions(administrator=True)
    async def revertmatch(self, interaction: discord.Interaction, match_id: str, reason: str | None = None) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can revert matches.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            match_id = match_id.strip().lower()
            result = self.match_history.get_result(match_id)
            if result is None or result.get("guild_id") != interaction.guild.id:
                await interaction.followup.send("No matching result in this server.", ephemeral=True)
                return
            if self.match_history.has_later_player_results(match_id):
                await interaction.followup.send(
                    "Revert later matches involving these players first, then retry this match.",
                    ephemeral=True,
                )
                return

            guild = interaction.guild
            ids = [p["user_id"] for p in result["players"]]
            if any(self.channels.user_in_active_match(uid) or
                   self.channels.user_queued_channel(uid) is not None for uid in ids):
                await interaction.followup.send(
                    "Wait until the affected players are out of queues and active matches.", ephemeral=True)
                return

            if not self._record_moderation_action(
                guild.id, match_id, interaction.user.id, "revert", (reason or "Staff reverted match result").strip()
            ):
                await interaction.followup.send("Could not save the audit record. Match was not reverted.", ephemeral=True)
                return

            # Prepare every snapshot before writing, with no Discord awaits in between.
            snapshots = {}
            for entry in result["players"]:
                uid = entry["user_id"]
                snapshot = entry.get("pre_profile")
                if not snapshot:
                    # Older entries recorded MMR but lacked a complete player snapshot.
                    snapshot = self.store.snapshot(uid)
                    inverse = -entry["delta"] if entry["won"] else entry["delta"]
                    previous = max(0, entry.get("pre_mmr", snapshot["scrim_mmr"] + inverse))
                    outcome = "wins" if entry["won"] else "losses"
                    fields = ["games_played", "career_games", outcome, "career_" + outcome]
                    if snapshot["season_key"] == self.store.active_season_key:
                        fields.extend(["season_games", "season_" + outcome])
                        snapshot["season_mmr_delta"] += previous - snapshot["scrim_mmr"]
                    for key in fields:
                        snapshot[key] = max(0, snapshot[key] - 1)
                    snapshot["scrim_mmr"] = previous
                    if snapshot["rank"] not in (None, Rank.S.value, Rank.X.value):
                        snapshot["rank"] = mmr_to_rank(previous).value
                snapshots[uid] = snapshot

            archive = self.match_history.archive
            if archive:
                archive.stage_revert(match_id, snapshots)
                self.channels.result_locks.update(ids)
            try:
                for uid, snapshot in snapshots.items():
                    self.store.restore_snapshot(uid, snapshot)
                self.match_history.remove_result(match_id)
            except (sqlite3.Error, OSError):
                if not archive:
                    raise
                logger.exception("Revert pending restart for %s", match_id)
                await interaction.followup.send("Revert interrupted. Players locked until storage is repaired and the bot restarts.", ephemeral=True)
                return
            if archive:
                self.channels.result_locks.difference_update(ids)
            role_errors = []
            for uid in ids:
                member = guild.get_member(uid)
                if member:
                    try:
                        await self._apply_rank_role(member, self.store.get(uid).rank)
                        await self.update_player_discord_roles(guild, uid)
                    except discord.HTTPException:
                        logger.exception("Role sync failed after reverting %s for %s", match_id, uid)
                        role_errors.append(f"<@{uid}>")

            mentions = " ".join(f"<@{p['user_id']}>" for p in result["players"])
            if role_errors:
                mentions += "\nCheck Discord roles for " + ", ".join(role_errors)
            await interaction.followup.send(
                f"\U0001f504 Reverted match `{match_id}`. MMR restored for:\n{mentions}",
                ephemeral=True,
            )
        except Exception as e:
            await interaction.followup.send(f"Error reverting match: {e}", ephemeral=True)
            raise

    @app_commands.command(name="join", description="Join the 6-man queue in this channel")
    async def join(self, interaction: discord.Interaction) -> None:
        if not self._require_scrim_channel(interaction):
            await interaction.response.send_message("This channel is not enabled for 6-mans.", ephemeral=True)
            return
        await self.handle_queue_join(interaction, interaction.channel_id)

    @app_commands.command(name="leave", description="Leave the scrim queue")
    async def leave(self, interaction: discord.Interaction) -> None:
        queued_channel = self.channels.user_queued_channel(interaction.user.id)
        if await self._reject_opening(interaction, queued_channel):
            return
        if queued_channel is None:
            await interaction.response.send_message("You are not in any queue.", ephemeral=True)
            return
        channel_id = queued_channel
        queue = self.channels.get_queue(channel_id)
        queued = next((player for player in queue.list_players() if player.user_id == interaction.user.id), None)
        if queued is None:
            await interaction.response.send_message("You are not in any queue.", ephemeral=True)
            return
        if self.queue_manager:
            remaining = [
                player for player in queue.list_players()
                if player.user_id != queued.user_id and not (queued.party_id is not None and player.party_id == queued.party_id)
            ]
            try:
                self.queue_manager.save_queue_roster(channel_id, remaining)
            except sqlite3.Error:
                await interaction.response.send_message("Queue storage is unavailable. You are still queued; please retry.", ephemeral=True)
                return
        self.channels.leave_any(interaction.user.id)
        queue = self.channels.get_queue(channel_id)
        await interaction.response.send_message(f"Left queue in <#{channel_id}> ({len(queue)}/{queue.max_size} remaining).", ephemeral=True)
        await self._refresh_panel(channel_id)

    @app_commands.command(name="queue", description="Refresh the queue panel for this channel")
    async def queue_status(self, interaction: discord.Interaction) -> None:
        if not self._require_scrim_channel(interaction):
            await interaction.response.send_message("This channel is not enabled for 6-mans.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        posted = self.queue_manager and await self.queue_manager.refresh_panel(interaction.channel_id, repost=True)
        await interaction.followup.send("Queue panel refreshed." if posted else "Could not refresh the queue panel.", ephemeral=True)

    @app_commands.command(name="clearqueue", description="Clear the queue in this channel (admin)")
    @app_commands.default_permissions(manage_guild=True)
    async def clear_queue(self, interaction: discord.Interaction) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.send_message("You need Manage Server permission to clear the queue.", ephemeral=True)
            return
        if await self._reject_opening(interaction, interaction.channel_id):
            return
        queue = self.channels.get_queue(interaction.channel_id)
        roster_signature = [(player.user_id, player.joined_at.isoformat()) for player in queue.list_players()]
        if not roster_signature:
            await interaction.response.send_message("The queue is already empty.", ephemeral=True)
            return
        view = StaffActionConfirmView(
            self, "clear_queue", {"channel_id": interaction.channel_id, "roster": roster_signature}, interaction.user.id
        )
        view.command_interaction = interaction
        await interaction.response.send_message(
            f"Clear all **{len(roster_signature)}** queued players from this channel? New joins cancel this confirmation.",
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="forcequeueadd", description="Force-add a ranked player to this queue (staff)")
    @app_commands.describe(player="Ranked player to add to this channel's queue")
    @app_commands.default_permissions(manage_guild=True)
    async def force_queue_add(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.send_message("You need Manage Server permission to edit the queue.", ephemeral=True)
            return
        if not self._require_scrim_channel(interaction):
            await interaction.response.send_message("Use this command in a channel enabled for 6-mans.", ephemeral=True)
            return
        channel_id = interaction.channel_id
        if await self._reject_opening(interaction, channel_id):
            return
        if self.queue_manager is None:
            await interaction.response.send_message("Queue storage is unavailable. No change was made.", ephemeral=True)
            return
        queue_rank = self._queue_rank_for_channel(interaction.guild, channel_id, player)
        queued_player = self._make_queued_player(player, queue_rank)
        if queued_player is None:
            await interaction.response.send_message("That player needs a rank before staff can add them.", ephemeral=True)
            return

        profile = self.store.get(player.id)
        if not approved_tracker(profile) or self._name_due(profile):
            await interaction.response.send_message(
                "This player needs a staff-approved /linktracker profile and a current name. "
                "Have them use /join to check what is missing.", ephemeral=True)
            return
        queue = self.channels.get_queue(channel_id)
        ok, error = self.channels.join(channel_id, queued_player)
        if not ok:
            await interaction.response.send_message(error, ephemeral=True)
            return
        try:
            self.queue_manager.save_staff_queue_change(
                channel_id,
                queue.list_players(),
                guild_id=interaction.guild.id,
                actor_id=interaction.user.id,
                action="force_queue_add",
                reason=f"Staff added player {player.id} to queue channel {channel_id}.",
            )
        except (sqlite3.Error, ValueError):
            self.channels.leave(channel_id, player.id)
            logger.exception("Could not persist staff queue add for player %s", player.id)
            await interaction.response.send_message("Queue storage or audit logging failed. No change was made.", ephemeral=True)
            return

        if queue.is_full():
            await self._open_queue(
                interaction,
                interaction.channel,
                f"Staff added {player.mention}; the queue is full ({len(queue)}/{queue.max_size}). Setting up the match room.",
            )
            return
        await interaction.response.send_message(
            f"✅ Added {player.mention} to this queue (**{len(queue)}/{queue.max_size}**). The action was recorded in the queue audit.",
            ephemeral=True,
        )
        await self._refresh_panel(channel_id)

    @app_commands.command(name="forcequeueremove", description="Force-remove a player from this queue (staff)")
    @app_commands.describe(player="Queued player to remove; their queued party leaves with them")
    @app_commands.default_permissions(manage_guild=True)
    async def force_queue_remove(self, interaction: discord.Interaction, player: discord.Member) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.send_message("You need Manage Server permission to edit the queue.", ephemeral=True)
            return
        if not self._require_scrim_channel(interaction):
            await interaction.response.send_message("Use this command in a channel enabled for 6-mans.", ephemeral=True)
            return
        channel_id = interaction.channel_id
        if await self._reject_opening(interaction, channel_id):
            return
        if self.queue_manager is None:
            await interaction.response.send_message("Queue storage is unavailable. No change was made.", ephemeral=True)
            return
        queue = self.channels.get_queue(channel_id)
        queued_player = next((item for item in queue.list_players() if item.user_id == player.id), None)
        if queued_player is None:
            await interaction.response.send_message(f"{player.mention} is not in this queue.", ephemeral=True)
            return
        removed_ids = {queued_player.user_id}
        if queued_player.party_id is not None:
            removed_ids.update(
                item.user_id for item in queue.list_players() if item.party_id == queued_player.party_id
            )
        remaining = [item for item in queue.list_players() if item.user_id not in removed_ids]
        try:
            self.queue_manager.save_staff_queue_change(
                channel_id,
                remaining,
                guild_id=interaction.guild.id,
                actor_id=interaction.user.id,
                action="force_queue_remove",
                reason=f"Staff removed player {player.id} from queue channel {channel_id}.",
            )
        except (sqlite3.Error, ValueError):
            logger.exception("Could not persist staff queue removal for player %s", player.id)
            await interaction.response.send_message("Queue storage or audit logging failed. No change was made.", ephemeral=True)
            return
        self.channels.leave(channel_id, player.id)
        party_note = " Their queued party was removed with them." if len(removed_ids) > 1 else ""
        await interaction.response.send_message(
            f"✅ Removed {player.mention} from this queue ({len(queue)}/{queue.max_size} remain).{party_note} Action recorded in queue audit.",
            ephemeral=True,
        )
        await self._refresh_panel(channel_id)

    async def handle_staff_confirmation(self, interaction, action: str, payload: dict) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.edit_message(content="You need Manage Server permission to confirm this action.", view=None)
            return
        if interaction.guild is None or interaction.channel_id != payload.get("channel_id"):
            await interaction.response.edit_message(content="This confirmation expired or moved to another channel.", view=None)
            return
        if action == "clear_queue":
            if await self._reject_opening(interaction, interaction.channel_id):
                return
            queue = self.channels.get_queue(interaction.channel_id)
            current_roster = [(player.user_id, player.joined_at.isoformat()) for player in queue.list_players()]
            if current_roster != payload.get("roster"):
                await interaction.response.edit_message(
                    content="The queue changed while this was waiting. Run `/clearqueue` again to confirm the current roster.",
                    view=None,
                )
                return
            if self.queue_manager:
                try:
                    self.queue_manager.clear_queue_roster(interaction.channel_id)
                except sqlite3.Error:
                    await interaction.response.edit_message(
                        content="Queue storage is unavailable. The queue was not cleared.", view=None
                    )
                    return
            count = self.channels.clear(interaction.channel_id)
            await interaction.response.edit_message(content=f"Cleared {count} player(s).", view=None)
            await self._refresh_panel(interaction.channel_id)
            return

        if action == "force_end":
            match_id = payload.get("match_id")
            match = self.channels.get_match(match_id)
            if match is None:
                await interaction.response.edit_message(content="That scrim already ended.", view=None)
                return
            if match.state in (MatchState.SAVE_FAILED, MatchState.FINALIZING, MatchState.ACTIVE):
                await interaction.response.edit_message(
                    content="This scrim changed while you were confirming. No action was taken.", view=None
                )
                return
            action_value = payload["result"]
            if action_value != "cancel" and match.state not in (MatchState.VOTING, MatchState.DISPUTED):
                await interaction.response.edit_message(content="Teams are no longer ready for a forced result.", view=None)
                return
            reason = (payload.get("reason") or (
                "Staff cancelled match without MMR changes" if action_value == "cancel"
                else "Staff forced the series result"
            )).strip()
            audit_action = "cancel" if action_value == "cancel" else f"force_{action_value}"
            if not self._record_moderation_action(
                interaction.guild.id, match.match_id, interaction.user.id, audit_action, reason
            ):
                await interaction.response.edit_message(content="Could not save the audit record. No action was taken.", view=None)
                return
            if action_value == "cancel":
                await interaction.response.edit_message(content=f"Cancelling scrim `{match.match_id}` without MMR changes.", view=None)
                await self._cancel_waiting(interaction.guild, match, "Cancelled by staff.")
            else:
                winner = TeamSide.ORANGE if action_value == "orange" else TeamSide.BLUE
                await interaction.response.edit_message(content="Saving the confirmed staff result…", view=None)
                message = await self._finalize_match_winner(interaction.guild, match, winner, forced=True)
                await interaction.followup.send(message, ephemeral=True)
            return

        await interaction.response.edit_message(content="This confirmation is no longer valid.", view=None)
        return

    def _staff_target(self, channel_id: int, match_id: str | None) -> tuple[ActiveMatch | None, str]:
        # Resolve in the invoking channel before any Discord request can yield.
        matches = self.channels.get_matches_for_channel(channel_id)
        if not matches:
            match = self.channels.find_match_in_channel(channel_id)
            matches = [match] if match else []
        if match_id is not None:
            matches = [m for m in matches if m.match_id == match_id.strip().lower()]
        if not matches:
            return None, "No matching active scrim here."
        if len(matches) > 1:
            ids = ", ".join(f"`{m.match_id}`" for m in matches[:20])
            return None, f"Several scrims are active. Specify match_id ({ids}) or use the match channel."
        return matches[0], ""

    @app_commands.command(name="forceend", description="Force end the active scrim (admin)")
    @app_commands.describe(reason="Optional reason saved to the moderation audit log")
    @app_commands.choices(action=[
        app_commands.Choice(name="Cancel - no MMR change", value="cancel"),
        app_commands.Choice(name="Orange wins", value="orange"),
        app_commands.Choice(name="Blue wins", value="blue"),
    ])
    @app_commands.default_permissions(manage_guild=True)
    async def force_end(self, interaction: discord.Interaction, action: app_commands.Choice[str],
                        match_id: str | None = None, reason: str | None = None) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.send_message("You need Manage Server permission to force-end matches.", ephemeral=True)
            return
        if interaction.guild is None:
            return
        match, error = self._staff_target(interaction.channel_id, match_id)
        if match is None:
            await interaction.response.send_message(error, ephemeral=True)
            return
        if self.channels.get_match(match.match_id) is not match:
            await interaction.response.send_message("That scrim already ended.", ephemeral=True)
            return
        if match.state == MatchState.SAVE_FAILED:
            await interaction.response.send_message("Storage recovery incomplete. Check player records and match history.", ephemeral=True)
            return
        if match.state in (MatchState.FINALIZING, MatchState.ACTIVE):
            await interaction.response.send_message("Match setup or completion is in progress.", ephemeral=True)
            return
        if action.value != "cancel" and match.state not in (MatchState.VOTING, MatchState.DISPUTED):
            await interaction.response.send_message("Teams have not been finalized.", ephemeral=True)
            return
        action_label = "cancel this match without MMR changes" if action.value == "cancel" else f"record {action.value.title()} as the forced series winner and apply MMR"
        view = StaffActionConfirmView(
            self,
            "force_end",
            {"channel_id": interaction.channel_id, "match_id": match.match_id,
             "result": action.value, "reason": reason},
            interaction.user.id,
        )
        view.command_interaction = interaction
        await interaction.response.send_message(
            f"Confirm: {action_label} for match `{match.match_id}`? This action is recorded in the staff audit.",
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="fixscrimaccess", description="Fix channel permissions for an active scrim (admin)")
    @app_commands.default_permissions(manage_guild=True)
    async def fix_scrim_access(self, interaction: discord.Interaction, match_id: str | None = None) -> None:
        if interaction.guild is None:
            return
        match, error = self._staff_target(interaction.channel_id, match_id)
        if match is None:
            await interaction.response.send_message(error, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if self.channels.get_match(match.match_id) is not match:
                await interaction.followup.send("That scrim already ended.", ephemeral=True)
                return
            updated = await apply_scrim_permissions(interaction.guild, match)
            await interaction.followup.send(f"Permissions refreshed on {updated} channel(s).", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"Error: {e}", ephemeral=True)
            raise

    @app_commands.command(name="forcestart", description="Start a match with queued players (admin)")
    @app_commands.default_permissions(manage_guild=True)
    async def force_start(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.channel, discord.TextChannel):
            return
        if await self._reject_opening(interaction, interaction.channel_id):
            return
        players = self.channels.get_queue(interaction.channel_id).list_players()
        if len(players) < 2 or len(players) % 2 != 0:
            await interaction.response.send_message("Need an even number of players, minimum 2.", ephemeral=True)
            return
        if not party_fits(players, len(players) // 2):
            await interaction.response.send_message("Starting now would split a party.", ephemeral=True)
            return
        await self._open_queue(interaction, interaction.channel)

    @app_commands.command(name="setrank", description="Set a player's rank (admin)")
    @app_commands.choices(rank=[app_commands.Choice(name=r[0], value=r[1]) for r in rank_choices()])
    @app_commands.default_permissions(manage_guild=True)
    async def set_rank(self, interaction: discord.Interaction, player: discord.Member, rank: app_commands.Choice[str]) -> None:
        rank_enum = Rank(rank.value)
        self.store.set_rank(player.id, rank_enum)
        await self._apply_rank_role(player, rank_enum)
        await interaction.response.send_message(f"Set <@{player.id}> to Rank {rank_enum.value}.")

    @app_commands.command(name="assignrlcs", description="Assign a verified RLCS placement rank (admin)")
    @app_commands.choices(rank=[
        app_commands.Choice(name="S — consistent Top 8 or one Top 4", value="S"),
        app_commands.Choice(name="X — consistent Top 12 or one Top 8", value="X"),
        app_commands.Choice(name="A — consistent Top 17 or one Top 12", value="A"),
        app_commands.Choice(name="B — consistent Top 32 or one Top 17", value="B"),
    ])
    @app_commands.default_permissions(manage_guild=True)
    async def assign_rlcs(self, interaction: discord.Interaction, player: discord.Member, rank: app_commands.Choice[str]) -> None:
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only admins can assign RLCS placement ranks.", ephemeral=True)
            return
        rank_enum = Rank(rank.value)
        profile = self.store.set_rank(player.id, rank_enum)
        await self._apply_rank_role(player, rank_enum)
        if interaction.guild:
            await self.update_player_discord_roles(interaction.guild, player.id)
        rule = {
            Rank.S: "consistent Top 8 or one Top 4",
            Rank.X: "consistent Top 12 or one Top 8",
            Rank.A: "consistent Top 17 or one Top 12",
            Rank.B: "consistent Top 32 or one Top 17",
        }[rank_enum]
        await interaction.response.send_message(
            f"Assigned {player.mention} the **Rank {rank_enum.value}** classification ({rule}); current MMR is {profile.effective_mmr}."
        )

    @app_commands.command(name="removerank", description="Remove one selected rank from a player (admin)")
    @app_commands.choices(rank=[
        app_commands.Choice(name=rank.value.title(), value=rank.value)
        for rank in (Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A, Rank.X, Rank.S)
    ])
    @app_commands.default_permissions(manage_guild=True)
    async def remove_rank(
        self, interaction: discord.Interaction, player: discord.Member, rank: app_commands.Choice[str]
    ) -> None:
        if not is_owner_or_manager(interaction):
            await interaction.response.send_message("You need Manage Server permission to remove a rank.", ephemeral=True)
            return
        selected_rank = Rank(rank.value)
        role_id = self.guild_store.get_rank_role(interaction.guild.id, selected_rank)
        role = interaction.guild.get_role(role_id) if role_id else None
        if role and role in player.roles:
            try:
                await player.remove_roles(role, reason=f"Rank {selected_rank.value} removed by staff")
            except discord.HTTPException:
                await interaction.response.send_message(
                    "Could not remove that rank role. Check the bot's role position and permissions.", ephemeral=True
                )
                return
        if self.store.get_rank(player.id) == selected_rank:
            self.store.set_rank(player.id, None)
        await interaction.response.send_message(
            f"Removed Rank {selected_rank.value} from <@{player.id}>. Other rank roles and queue MMR were kept."
        )

    @app_commands.command(name="resetrankcheck", description="Reset a player's rank check (admin)")
    @app_commands.default_permissions(manage_guild=True)
    async def reset_rank_check(self, interaction: discord.Interaction, player: discord.Member) -> None:
        self.store.reset_rank_check(player.id)
        await interaction.response.send_message(f"Rank check reset for <@{player.id}>.", ephemeral=True)

    @app_commands.command(name="register", description="Register yourself to play 6-mans")
    async def register(self, interaction: discord.Interaction) -> None:
        await self.handle_register(interaction)

    setup = app_commands.Group(name="setup", description="Configure the scrim bot (admin)", default_permissions=discord.Permissions(manage_guild=True))

    async def _sync_staff(self, guild, **kwargs):
        if not hasattr(self, "staff_access"):
            return
        try:
            await self.staff_access.sync(guild, **kwargs)
        except (OSError, discord.HTTPException):
            logger.exception("Could not sync staff permissions for %s", guild.id)

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            await self._check_missing_queues(guild)
            await self._sync_staff(guild)

    async def _check_missing_queues(self, guild):
        for cid in self.guild_store.list_scrim_channels(guild.id):
            if guild.get_channel(cid) is not None:
                continue
            try:
                await guild.fetch_channel(cid)
            except discord.NotFound as exc:
                if exc.code == 10003:  # Unknown Channel
                    await self._forget_deleted_queue(guild.id, cid)
            except (discord.HTTPException, discord.InvalidData, OSError, asyncio.TimeoutError):
                logger.warning("Could not verify queue %s in %s. Keeping settings.", cid, guild.id)

    async def _forget_deleted_queue(self, gid, cid):
        # Serialize with staff sync so it cannot restore a stale permissions snapshot.
        async with self.staff_access.locks[gid]:
            if not self.guild_store.is_scrim_channel(gid, cid):
                return
            try:
                # Keep the guild entry until SQLite succeeds so a reconnect can retry.
                if self.queue_manager:
                    self.queue_manager.forget_deleted_queue(cid)
                self.channels.clear(cid)
                self.guild_store.forget_deleted_queue(gid, cid)
            except (sqlite3.Error, OSError):
                logger.exception("Failed to clean up deleted queue %s in %s", cid, gid)
                return
            logger.info("Removed deleted queue %s in %s", cid, gid)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if isinstance(channel, discord.TextChannel) and self.guild_store.is_scrim_channel(channel.guild.id, channel.id):
            await self._forget_deleted_queue(channel.guild.id, channel.id)
        elif isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
            await self.staff_access.forget_deleted(channel.guild.id, channel.id)

    @setup.command(name="staffrole", description="Set the moderator and Tracker reviewer role, or clear it (admin)")
    @app_commands.describe(role="Dedicated staff role", clear="Remove the staff role and restore prior access")
    async def setup_staffrole(self, interaction: discord.Interaction, role: discord.Role | None = None,
                              clear: bool = False):
        guild = interaction.guild
        if not is_owner_or_admin(interaction):
            await interaction.response.send_message("Only the owner or an administrator can assign staff.", ephemeral=True)
            return
        if (role is None) != clear:
            await interaction.response.send_message("Choose a staff role or set clear to True.", ephemeral=True)
            return
        if role and (role.guild.id != guild.id or role.is_default() or role.managed
                     or role.id in self.guild_store.all_rank_roles(guild.id).values()
                     or role.id in self.rank_roles_store.all_tier_role_ids(guild.id)):
            await interaction.response.send_message("Choose a dedicated staff role, separate from ranks and bots.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await self._check_missing_queues(guild)
            failed = await self.staff_access.sync(guild, change=True, role=role)
        except OSError:
            await interaction.followup.send("Storage error. Check /setup list and rerun /setup staffrole.", ephemeral=True)
            return
        message = (f"{role.mention} can verify Trackers, read and write in queues and join match voice channels."
                   if role else "Staff role cleared.")
        if failed:
            message = (f"Role setting saved. Could not update {len(failed)} channel permissions including "
                       + ", ".join(f"<#{cid}>" for cid in failed[:8])
                       + ". Check Manage Roles and rerun this command.")
        await interaction.followup.send(message, ephemeral=True)

    async def _enable_channel(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.channel, discord.TextChannel) or interaction.guild is None:
            return False
        try:
            self.guild_store.add_scrim_channel(interaction.guild.id, interaction.channel_id)
            await self._sync_staff(interaction.guild)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except OSError:
            logger.exception("Cannot save channel setup")
            await interaction.response.send_message("Could not save channel settings. Try again.", ephemeral=True)
            return False
        return True

    @setup.command(name="trackercooldown", description="Set the wait after Tracker approval in minutes. Zero disables it.")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_trackercooldown(self, interaction: discord.Interaction,
                                    minutes: app_commands.Range[int, 0, 525600]):
        if not interaction.permissions.manage_guild:
            await interaction.response.send_message("You need Manage Server.", ephemeral=True)
            return
        try:
            self.guild_store.set_tracker_cooldown(interaction.guild.id, minutes)
            message = (f"Players must wait {minutes:,} minutes after approval to submit again."
                       if minutes else "Tracker cooldown disabled.")
        except OSError:
            message = "Could not save the cooldown. Previous setting retained."
        await interaction.response.send_message(message, ephemeral=True)

    @setup.command(name="trackerchannels", description="Set player and private staff Tracker channels, or omit both to reset")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_trackerchannels(self, interaction: discord.Interaction,
                                    players: discord.TextChannel | None = None,
                                    staff: discord.TextChannel | None = None):
        guild = interaction.guild
        if not interaction.permissions.manage_guild:
            message = "You need Manage Server."
        elif (players is None) != (staff is None):
            message = "Select both channels or omit both to reset."
        elif staff and (players.guild.id != guild.id or players.id == staff.id
                        or not self._review_channel_ready(guild, staff)
                        or not staff.permissions_for(interaction.user).view_channel
                        or not players.permissions_for(guild.me).view_channel
                        or not players.permissions_for(guild.me).send_messages
                        or self.channels.find_match_in_channel(staff.id)
                        or self.channels.find_match_in_channel(players.id)):
            message = ("Choose two different permanent channels the bot can see and post in. "
                       "Hide staff review from @everyone, grant yourself access and give the bot Embed Links.")
        else:
            try:
                self.guild_store.set_tracker_channels(guild.id, players and players.id, staff and staff.id)
                await self._sync_staff(guild)
                message = (f"Submit in {players.mention}. Review and verify in {staff.mention}."
                           if staff else "Tracker routing reset. Use enabled bot channels again.")
            except ValueError as exc:
                message = str(exc)
            except OSError:
                message = "Could not save Tracker channels. Previous settings retained."
        await interaction.response.send_message(message, ephemeral=True)

    @setup.command(name="queuepanel", description="Enable this channel and post or refresh its queue panel")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_queue_panel(self, interaction: discord.Interaction) -> None:
        if not await self._enable_channel(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        posted = self.queue_manager and await self.queue_manager.create_panel(interaction.channel)
        await interaction.followup.send(
            "Channel enabled and queue panel posted." if posted else
            "Channel enabled, but the panel could not be posted. Run `/setup validate` here and retry.",
            ephemeral=True,
        )

    @setup.command(name="scrimcategory", description="Category where temporary scrim channels are created")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_scrim_category(self, interaction: discord.Interaction, category: discord.CategoryChannel) -> None:
        self.guild_store.set_scrim_category(interaction.guild.id, category.id)
        await interaction.response.send_message(f"Scrim channels will be created under {category.mention}.", ephemeral=True)

    @setup.command(name="rankrole", description="Link a Discord role to a rank tier")
    @app_commands.choices(rank=[app_commands.Choice(name=r[0], value=r[1]) for r in queue_rank_choices()])
    @app_commands.default_permissions(manage_guild=True)
    async def setup_rank_role(self, interaction: discord.Interaction, rank: app_commands.Choice[str], role: discord.Role) -> None:
        if self.guild_store.staff_role(interaction.guild.id) == role.id:
            await interaction.response.send_message("Choose a separate rank role from the staff role.", ephemeral=True)
            return
        self.guild_store.set_rank_role(interaction.guild.id, Rank(rank.value), role.id)
        await interaction.response.send_message(f"Rank {rank.value} -> {role.mention}.", ephemeral=True)

    @setup.command(name="removerankrole", description="Unlink the Discord role for a rank tier")
    @app_commands.choices(rank=[app_commands.Choice(name=r[0], value=r[1]) for r in queue_rank_choices()])
    @app_commands.default_permissions(manage_guild=True)
    async def setup_remove_rank_role(self, interaction: discord.Interaction, rank: app_commands.Choice[str]) -> None:
        self.guild_store.remove_rank_role(interaction.guild.id, Rank(rank.value))
        await interaction.response.send_message(f"Removed linked role for Rank {rank.value}.", ephemeral=True)

    @setup.command(name="scrimchannel", description="Enable bot commands in this text channel")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_scrim_channel(self, interaction: discord.Interaction) -> None:
        if not await self._enable_channel(interaction):
            return
        await interaction.response.send_message(
            "Enabled this channel. Run `/setup queuepanel` here to post the queue.", ephemeral=True
        )

    @setup.command(name="removescrimchannel", description="Disable 6-man queues in this channel")
    @app_commands.default_permissions(manage_guild=True)
    async def remove_scrim_channel(self, interaction: discord.Interaction) -> None:
        if await self._reject_opening(interaction, interaction.channel_id):
            return
        if self.channels.get_matches_for_channel(interaction.channel_id):
            await interaction.response.send_message("Finish or cancel active matches before disabling this channel.", ephemeral=True)
            return
        try:
            self.guild_store.remove_scrim_channel(interaction.guild.id, interaction.channel_id)
            await self._sync_staff(interaction.guild)
        except OSError:
            logger.exception("Cannot disable channel")
            await interaction.response.send_message("Could not save channel settings. Try again.", ephemeral=True)
            return
        self.channels.clear(interaction.channel_id)
        if self.queue_manager:
            try:
                self.queue_manager.clear_queue_roster(interaction.channel_id)
            except sqlite3.Error:
                logger.exception("Could not clear disabled channel roster")
                await interaction.response.send_message(
                    "Channel disabled. Retry roster cleanup before re-enabling it.", ephemeral=True
                )
                return
        await interaction.response.send_message("This channel is no longer enabled for 6-mans.", ephemeral=True)

    @setup.command(name="list", description="Show bot configuration")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_list(self, interaction: discord.Interaction) -> None:
        gid = interaction.guild.id
        embed = discord.Embed(title="Server Configuration", color=discord.Color.dark_grey())
        roles = self.guild_store.all_rank_roles(gid)
        if roles:
            embed.add_field(name="Rank Roles", value="\n".join(f"Rank {k}: <@&{v}>" for k, v in sorted(roles.items())), inline=False)
        channels = self.guild_store.list_scrim_channels(gid)
        if channels:
            embed.add_field(
                name="Enabled Channels",
                value="\n".join(f"<#{cid}>" for cid in channels),
                inline=False,
            )
        staff_id = self.guild_store.staff_role(gid)
        embed.add_field(name="Staff role", value=f"<@&{staff_id}>" if staff_id else "Not set")
        minutes = self.guild_store.tracker_cooldown(gid)
        embed.add_field(name="Tracker cooldown", value=f"{minutes:,} minutes" if minutes else "Off")
        link, staff = self.guild_store.tracker_channels(gid)
        if link:
            embed.add_field(name="Tracker", value=f"Submit <#{link}> | Review <#{staff}>", inline=False)
        panels = self.guild_store.all_queue_panels(gid)
        if panels:
            embed.add_field(name="Queue Panels", value="\n".join(f"<#{cid}>" for cid in panels), inline=False)
        cat_id = self.guild_store.get_scrim_category(gid)
        if cat_id:
            embed.add_field(name="Scrim Category", value=f"<#{cat_id}>", inline=False)
        tiers = self.rank_roles_store.all_tiers(gid)
        if tiers:
            tier_lines = []
            for t in sorted(tiers, key=lambda x: x.get("min_mmr", 0)):
                tier_lines.append(
                    f"**{t['rank_name']}**: {t['min_mmr']}-{t['max_mmr']} MMR → <@&{t['role_id']}>"
                )
            embed.add_field(name="MMR Rank Tiers", value="\n".join(tier_lines), inline=False)
        links = self.guild_store.all_channel_rank_links(gid)
        if links:
            link_lines = []
            for ch_id, rl_id in sorted(links.items()):
                link_lines.append(f"<#{ch_id}> → <@&{rl_id}>")
            embed.add_field(name="Channel Rank Links", value="\n".join(link_lines), inline=False)
        pings = self.guild_store.get_ping_buttons(gid)
        if pings:
            ping_lines = []
            for ch_id, cfg in sorted(pings.items()):
                ping_lines.append(f"<#{ch_id}> → <@&{cfg['role_id']}> (cooldown: {cfg['cooldown']}s)")
            embed.add_field(name="Ping Buttons", value="\n".join(ping_lines), inline=False)
        apply_branding(embed, "STAFF CONFIGURATION")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @setup.command(name="validate", description="Check bot permissions, roles, channels, and intents")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_validate(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Run this check in a server.", ephemeral=True)
            return

        checks = validate_guild_setup(
            interaction.guild,
            interaction.guild.me,
            self.config,
            self.guild_store,
            channel_id=interaction.channel_id,
            member_intent=self.bot.intents.members,
            voice_state_intent=self.bot.intents.voice_states,
        )
        embed = discord.Embed(
            title="Setup Readiness Check",
            description="Read-only review. Fix any warnings or failures, then run `/setup validate` again.",
            color=discord.Color.green() if all(check.status != "FAIL" for check in checks) else discord.Color.red(),
        )
        for check in checks:
            icon = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}[check.status]
            embed.add_field(name=f"{icon} {check.label}", value=check.detail[:1024], inline=False)
        apply_branding(
            embed,
            "STAFF SETUP",
            footer_text="Read-only check · does not change permissions or configuration.",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @setup.command(name="pingbutton", description="Set a ping button for this channel")
    @app_commands.describe(
        role="Discord role to ping",
        cooldown="Cooldown in seconds between pings (default 120)",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def setup_pingbutton(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        cooldown: app_commands.Range[int, 10, 3600] = 120,
    ) -> None:
        self.guild_store.set_ping_button(interaction.guild.id, interaction.channel_id, role.id, cooldown)
        await interaction.response.send_message(
            f"\U0001f514 Ping button set for {role.mention} (cooldown: {cooldown}s). "
            "The button will appear on the queue panel.",
            ephemeral=True,
        )

    @setup.command(name="remove_pingbutton", description="Remove the ping button from this channel")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_remove_pingbutton(self, interaction: discord.Interaction) -> None:
        if self.guild_store.remove_ping_button(interaction.guild.id, interaction.channel_id):
            await interaction.response.send_message("\U0001f514 Ping button removed from this channel.", ephemeral=True)
        else:
            await interaction.response.send_message("No ping button configured for this channel.", ephemeral=True)

    ranks = app_commands.Group(name="ranks", description="Configure MMR-based rank roles (admin)", parent=setup)

    @ranks.command(name="set", description="Set an MMR tier -> Discord role mapping")
    @app_commands.describe(
        rank_name="Display name for this tier (e.g. 'Rank A')",
        min_mmr="Minimum MMR for this tier",
        max_mmr="Maximum MMR for this tier",
        role="Discord role to assign",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def setup_ranks_set(
        self,
        interaction: discord.Interaction,
        rank_name: str,
        min_mmr: app_commands.Range[int, 0, 9999],
        max_mmr: app_commands.Range[int, 0, 9999],
        role: discord.Role,
    ) -> None:
        if min_mmr > max_mmr:
            await interaction.response.send_message("min_mmr must be less than or equal to max_mmr.", ephemeral=True)
            return
        if self.guild_store.staff_role(interaction.guild.id) == role.id:
            await interaction.response.send_message("Choose a separate tier role from the staff role.", ephemeral=True)
            return
        self.rank_roles_store.set_tier(interaction.guild.id, rank_name, min_mmr, max_mmr, role.id)
        await interaction.response.send_message(
            f"Set tier **{rank_name}**: {min_mmr}-{max_mmr} MMR → {role.mention}", ephemeral=True
        )

    @ranks.command(name="remove", description="Remove an MMR tier")
    @app_commands.describe(rank_name="Display name of the tier to remove")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_ranks_remove(self, interaction: discord.Interaction, rank_name: str) -> None:
        if self.rank_roles_store.remove_tier(interaction.guild.id, rank_name):
            await interaction.response.send_message(f"Removed tier **{rank_name}**.", ephemeral=True)
        else:
            await interaction.response.send_message(f"No tier named **{rank_name}** found.", ephemeral=True)

    @ranks.command(name="list", description="List all MMR tiers")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_ranks_list(self, interaction: discord.Interaction) -> None:
        tiers = self.rank_roles_store.all_tiers(interaction.guild.id)
        if not tiers:
            await interaction.response.send_message("No MMR tiers configured.", ephemeral=True)
            return
        lines = []
        for t in sorted(tiers, key=lambda x: x.get("min_mmr", 0)):
            lines.append(f"**{t['rank_name']}**: {t['min_mmr']}-{t['max_mmr']} MMR → <@&{t['role_id']}>")
        embed = discord.Embed(
            title="MMR Role Tiers",
            description="\n".join(lines),
            color=0x2B2D31,
        )
        apply_branding(embed, "STAFF CONFIGURATION")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @setup.command(name="queuerank", description="Check or set this channel's queue rank without changing Discord permissions")
    @app_commands.describe(rank="Select the queue rank, Clear to unlink, or leave blank to check")
    @app_commands.choices(rank=[app_commands.Choice(name=name, value=value)
                                for name, value in queue_rank_choices() + [("Clear", "clear")]])
    async def setup_queuerank(self, interaction: discord.Interaction,
                              rank: app_commands.Choice[str] | None = None):
        guild, cid = interaction.guild, interaction.channel_id
        if not guild or not isinstance(interaction.channel, discord.TextChannel) or not interaction.permissions.manage_guild:
            await interaction.response.send_message("Manage Server is required in a server text channel.", ephemeral=True)
            return
        store = self.guild_store
        current = store.get_channel_rank_link(guild.id, cid)
        if rank is None:
            mapped = self._queue_rank_for_channel(guild, cid, interaction.user) if current else None
            status = mapped.value if mapped else ("Unresolved role" if current else "Unmapped")
            await interaction.response.send_message(f"<#{cid}> | Queue rank **{status}**", ephemeral=True)
            return
        if (cid in self._opening or self.channels.get_matches_for_channel(cid)
                or len(self.channels.get_queue(cid))):
            await interaction.response.send_message("Finish active matches and empty this queue first.", ephemeral=True)
            return
        try:
            if rank.value == "clear":
                store.remove_channel_rank_link(guild.id, cid)
                message = f"Removed the queue rank from <#{cid}>."
            else:
                target = Rank(rank.value)
                role_id = store.get_rank_role(guild.id, target)
                if role_id is None:
                    expected = "Universal" if target == Rank.UNIVERSAL else f"Rank {target.value}"
                    matches = [r for r in guild.roles if r.name.strip().casefold() == expected.casefold()]
                    role_id = matches[0].id if len(matches) == 1 else None
                if (not role_id or not guild.get_role(role_id)
                        or any(other != target and store.get_rank_role(guild.id, other) == role_id for other in Rank)):
                    await interaction.response.send_message(
                        "No unique rank role found. Configure /setup rankrole in an enabled bot channel first.",
                        ephemeral=True)
                    return
                store.set_channel_rank_link(guild.id, cid, role_id)
                message = f"Mapped <#{cid}> to **{target.value}** for SSA 6 Mans."
        except OSError:
            message = "Could not save the mapping. The previous setting is unchanged."
        await interaction.response.send_message(message + " Discord permissions and panels are unchanged.", ephemeral=True)

    channel_rank = app_commands.Group(name="channel_rank", description="Link a channel to a rank role (admin)", parent=setup)

    @channel_rank.command(name="set", description="Restrict a channel to a specific rank role")
    @app_commands.describe(
        channel="Text or voice channel to restrict",
        rank_role="Discord role that should have access",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def setup_channel_rank_set(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.VoiceChannel | discord.CategoryChannel,
        rank_role: discord.Role,
    ) -> None:
        guild = interaction.guild
        self.guild_store.set_channel_rank_link(guild.id, channel.id, rank_role.id)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False, view_channel=False),
            rank_role: discord.PermissionOverwrite(read_messages=True, view_channel=True, send_messages=True, connect=True, speak=True),
        }
        staff_id = self.guild_store.staff_role(guild.id)
        if staff_id and channel.id in self.staff_access.targets(guild.id):
            staff = guild.get_role(staff_id)
            if staff and staff != rank_role:
                overwrites[staff] = channel.overwrites_for(staff)
        try:
            await channel.edit(overwrites=overwrites, reason=f"Channel restricted to {rank_role.name}")
            await interaction.response.send_message(
                f"🔒 {channel.mention} is now restricted to {rank_role.mention}.", ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                f"Saved link but missing permissions to edit {channel.mention}.", ephemeral=True
            )

    @channel_rank.command(name="remove", description="Remove rank role restriction from a channel")
    @app_commands.describe(channel="Channel to unlock")
    @app_commands.default_permissions(manage_guild=True)
    async def setup_channel_rank_remove(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.VoiceChannel | discord.CategoryChannel,
    ) -> None:
        guild = interaction.guild
        if self.guild_store.remove_channel_rank_link(guild.id, channel.id):
            await interaction.response.send_message(f"🔓 {channel.mention} is now unrestricted.", ephemeral=True)
        else:
            await interaction.response.send_message(f"{channel.mention} has no rank link.", ephemeral=True)
