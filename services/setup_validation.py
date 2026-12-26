"""Read-only checks for the Discord bot's configured guild setup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import discord

from config import Config
from models.guild_store import GuildStore


@dataclass(frozen=True)
class SetupCheck:
    status: Literal["PASS", "WARN", "FAIL"]
    label: str
    detail: str


def validate_guild_setup(
    guild: discord.Guild,
    bot_member: discord.Member | None,
    config: Config,
    guild_store: GuildStore,
    *,
    channel_id: int | None = None,
    member_intent: bool,
    voice_state_intent: bool,
) -> list[SetupCheck]:
    """Return actionable setup findings without modifying Discord or stored config."""
    checks: list[SetupCheck] = []
    channel_id = channel_id or config.bot_channel_id
    channel = guild.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        checks.append(SetupCheck(
            "FAIL", "Allowed bot channel",
            f"Channel {channel_id} is missing or is not a text channel. Run setup in a server text channel.",
        ))
    else:
        checks.append(SetupCheck("PASS", "Allowed bot channel", f"Using {channel.mention} for bot commands and public messages."))

    if bot_member is None:
        checks.append(SetupCheck("FAIL", "Bot member", "The bot member is not available in this guild cache. Confirm the bot is in this server and restart it."))
        return checks

    if isinstance(channel, discord.TextChannel):
        channel_permissions = channel.permissions_for(bot_member)
        missing = [
            name for name in ("view_channel", "send_messages", "embed_links", "read_message_history")
            if not getattr(channel_permissions, name, False)
        ]
        if missing:
            checks.append(SetupCheck(
                "FAIL", "Bot channel permissions",
                f"Grant the bot {', '.join(missing)} in {channel.mention} (including channel overwrites).",
            ))
        else:
            checks.append(SetupCheck("PASS", "Bot channel permissions", f"View, send, embeds, and history are allowed in {channel.mention}."))

    guild_permissions = bot_member.guild_permissions
    for permission, label, action in (
        ("manage_channels", "Create and clean up scrim channels", "Grant the bot Manage Channels in the server."),
        ("move_members", "Move players into team voice", "Grant the bot Move Members in the server."),
    ):
        if getattr(guild_permissions, permission, False):
            checks.append(SetupCheck("PASS", label, "The bot has the required server permission."))
        else:
            checks.append(SetupCheck("FAIL", label, action))

    if member_intent:
        checks.append(SetupCheck("PASS", "Server Members Intent", "The bot requests the members intent."))
    else:
        checks.append(SetupCheck("FAIL", "Server Members Intent", "Enable Server Members Intent in the Discord Developer Portal and restart the bot."))

    if voice_state_intent:
        checks.append(SetupCheck("PASS", "Voice state tracking", "The bot requests voice-state updates for ready checks."))
    else:
        checks.append(SetupCheck("FAIL", "Voice state tracking", "Enable voice_states in the bot intents and restart it; ready checks cannot work without voice updates."))

    category_id = guild_store.get_scrim_category(guild.id)
    if category_id is None:
        checks.append(SetupCheck("WARN", "Scrim category", "No category is configured. Run /setup scrimcategory if temporary voice channels should be grouped."))
    elif not isinstance(guild.get_channel(category_id), discord.CategoryChannel):
        checks.append(SetupCheck("WARN", "Scrim category", f"Configured category {category_id} is unavailable. Select a current category with /setup scrimcategory."))
    else:
        checks.append(SetupCheck("PASS", "Scrim category", f"Configured category <#{category_id}> is available."))

    role_findings = []
    rank_roles = guild_store.all_rank_roles(guild.id)
    if rank_roles and not guild_permissions.manage_roles:
        role_findings.append("Grant the bot Manage Roles so it can apply linked rank roles.")
    for rank_name, role_id in rank_roles.items():
        role = guild.get_role(role_id)
        if role is None:
            role_findings.append(f"Rank {rank_name}: role {role_id} is missing; re-link it with /setup rankrole.")
        elif role >= bot_member.top_role:
            role_findings.append(f"Rank {rank_name}: move the bot's highest role above {role.mention} in Server Settings → Roles.")
    if role_findings:
        checks.append(SetupCheck("FAIL", "Rank role hierarchy", " ".join(role_findings)))
    elif rank_roles:
        checks.append(SetupCheck("PASS", "Rank role hierarchy", "Linked rank roles exist below the bot's highest role."))
    else:
        checks.append(SetupCheck("WARN", "Rank role hierarchy", "No rank roles are linked. Use /setup rankrole if automatic role updates are wanted."))

    return checks
