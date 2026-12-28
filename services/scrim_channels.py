import logging
import re
from collections.abc import Callable
from contextlib import AsyncExitStack

import discord

from models.match import ActiveMatch
from models.queue import QueuedPlayer

logger = logging.getLogger(__name__)


def sanitize_channel_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\- ]", "", name.lower().strip())
    cleaned = cleaned.replace(" ", "-")
    cleaned = re.sub(r"-+", "-", cleaned).strip("-")
    return cleaned[:90] or "scrim"


def resolve_category(
    guild: discord.Guild,
    queue_channel: discord.TextChannel,
    category_id: int | None,
) -> discord.CategoryChannel | None:
    if category_id:
        channel = guild.get_channel(category_id)
        if isinstance(channel, discord.CategoryChannel):
            return channel
    return queue_channel.category


def _staff_overwrites(guild: discord.Guild) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    staff = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        connect=True,
        speak=True,
        move_members=True,
    )
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {}
    for role in guild.roles:
        if role.is_default():
            continue
        if role.permissions.administrator or role.permissions.manage_guild:
            overwrites[role] = staff
    return overwrites


def build_lobby_overwrites(
    guild: discord.Guild,
    player_ids: set[int],
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            manage_channels=True,
            manage_permissions=True,
            send_messages=True,
            connect=True,
            move_members=True,
            speak=True,
        ),
    }
    player_perms = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        connect=True,
        speak=True,
        stream=True,
    )
    for user_id in player_ids:
        overwrites[discord.Object(id=user_id)] = player_perms
    overwrites.update(_staff_overwrites(guild))
    return overwrites


def build_team_voice_overwrites(
    guild: discord.Guild,
    team_ids: set[int],
    opponent_ids: set[int],
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            manage_channels=True,
            connect=True,
            move_members=True,
            speak=True,
        ),
    }
    team = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, stream=True)
    # @everyone already denies Connect. A member-level denial would also
    # override an explicit staff role grant when the moderator is playing.
    blocked = discord.PermissionOverwrite(view_channel=True, speak=False)
    for user_id in team_ids:
        overwrites[discord.Object(id=user_id)] = team
    for user_id in opponent_ids:
        overwrites[discord.Object(id=user_id)] = blocked
    overwrites.update(_staff_overwrites(guild))
    return overwrites


async def _discard_lobby_channel(channel: discord.TextChannel | discord.VoiceChannel) -> None:
    try:
        await channel.delete(reason="Lobby setup did not finish")
    except discord.NotFound:
        pass
    except discord.HTTPException:
        logger.exception("Failed to remove incomplete lobby channel %s", channel.id)


async def create_lobby_channels(
    guild: discord.Guild,
    match: ActiveMatch,
    category: discord.CategoryChannel | None,
    rollback: AsyncExitStack,
    *,
    on_channel_created: Callable[[int], None] | None = None,
) -> tuple[discord.TextChannel, discord.VoiceChannel]:
    overwrites = build_lobby_overwrites(guild, match.all_player_ids)
    prefix = match.channel_prefix
    number = match.match_number
    text = await guild.create_text_channel(
        f"{prefix[:75]}-chat-{number}",
        category=category,
        overwrites=overwrites,
        reason="6-man scrim lobby",
    )
    rollback.push_async_callback(_discard_lobby_channel, text)
    if on_channel_created:
        on_channel_created(text.id)
    voice = await guild.create_voice_channel(
        f"{prefix}-lobby-{number}",
        category=category,
        overwrites=overwrites,
        reason="6-man scrim lobby voice",
    )
    rollback.push_async_callback(_discard_lobby_channel, voice)
    if on_channel_created:
        on_channel_created(voice.id)
    return text, voice


async def create_team_voice_channels(
    guild: discord.Guild,
    match: ActiveMatch,
    category: discord.CategoryChannel | None,
    rollback: AsyncExitStack,
    *,
    on_channel_created: Callable[[int], None] | None = None,
) -> tuple[discord.VoiceChannel, discord.VoiceChannel]:
    orange_ids = {p.user_id for p in match.team_orange}
    blue_ids = {p.user_id for p in match.team_blue}
    prefix = match.channel_prefix
    number = match.match_number
    orange = await guild.create_voice_channel(
        f"{prefix}-orange-{number}",
        category=category,
        overwrites=build_team_voice_overwrites(guild, orange_ids, blue_ids),
        reason="6-man orange team",
    )
    rollback.push_async_callback(_discard_lobby_channel, orange)
    if on_channel_created:
        on_channel_created(orange.id)
    blue = await guild.create_voice_channel(
        f"{prefix}-blue-{number}",
        category=category,
        overwrites=build_team_voice_overwrites(guild, blue_ids, orange_ids),
        reason="6-man blue team",
    )
    rollback.push_async_callback(_discard_lobby_channel, blue)
    if on_channel_created:
        on_channel_created(blue.id)
    return orange, blue


async def apply_scrim_permissions(guild: discord.Guild, match: ActiveMatch) -> int:
    updated = 0
    if match.lobby_voice_id:
        channel = guild.get_channel(match.lobby_voice_id)
        if isinstance(channel, discord.VoiceChannel):
            for target, perms in build_lobby_overwrites(guild, match.all_player_ids).items():
                await channel.set_permissions(target, overwrite=perms)
            updated += 1

    if match.text_channel_id and match.text_channel_id != match.lobby_channel_id:
        channel = guild.get_channel(match.text_channel_id)
        if isinstance(channel, discord.TextChannel):
            for target, perms in build_lobby_overwrites(guild, match.all_player_ids).items():
                await channel.set_permissions(target, overwrite=perms)
            updated += 1

    if match.voice_orange_id and match.team_orange:
        channel = guild.get_channel(match.voice_orange_id)
        if isinstance(channel, discord.VoiceChannel):
            for target, perms in build_team_voice_overwrites(
                guild,
                {p.user_id for p in match.team_orange},
                {p.user_id for p in match.team_blue},
            ).items():
                await channel.set_permissions(target, overwrite=perms)
            updated += 1

    if match.voice_blue_id and match.team_blue:
        channel = guild.get_channel(match.voice_blue_id)
        if isinstance(channel, discord.VoiceChannel):
            for target, perms in build_team_voice_overwrites(
                guild,
                {p.user_id for p in match.team_blue},
                {p.user_id for p in match.team_orange},
            ).items():
                await channel.set_permissions(target, overwrite=perms)
            updated += 1

    return updated


async def delete_scrim_channels(guild: discord.Guild, match: ActiveMatch) -> bool:
    cleaned = True
    for channel_id in match.all_channel_ids():
        if channel_id == match.lobby_channel_id:
            continue
        channel = guild.get_channel(channel_id)
        if channel:
            try:
                await channel.delete(reason="6-man scrim finished")
            except discord.NotFound:
                pass
            except discord.HTTPException:
                cleaned = False
                logger.exception("Could not delete scrim channel %s", channel_id)
    return cleaned


def format_team_list(team: list[QueuedPlayer], label: str) -> str:
    lines = [f"**{label}**"]
    for player in team:
        lines.append(f"* <@{player.user_id}> - {player.mmr} MMR (Rank {player.rank.value})")
    average_mmr = round(sum(player.mmr for player in team) / len(team)) if team else 0
    lines.append(f"*Average: {average_mmr:,} MMR*")
    return "\n".join(lines)
