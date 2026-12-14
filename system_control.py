"""
SSA 6 Mans — Emergency kill-switch + global command tree sync.
"""

import logging
import os
import sys

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("scrim-bot")


class SystemControlCog(commands.Cog):
    """Owner-only bot administration: shutdown, command tree sync."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ── Owner predicate ─────────────────────────────────────────────

    def _is_owner(self, interaction: discord.Interaction) -> bool:
        app_info = self.bot.application_id
        return interaction.user.id == app_info or interaction.user.id in self.bot.owner_ids

    # ── Shutdown ────────────────────────────────────────────────────

    @app_commands.command(name="shutdown_bot", description="[OWNER] Force-stop the bot process")
    @app_commands.default_permissions(administrator=True)
    async def shutdown_bot(self, interaction: discord.Interaction) -> None:
        if not self._is_owner(interaction):
            await interaction.response.send_message("Only the bot owner can use this command.", ephemeral=True)
            return
        await interaction.response.send_message("\U0001f6d1 Shutting down bot... Goodbye.", ephemeral=True)
        logger.warning("Shutdown requested by %s (id=%s)", interaction.user, interaction.user.id)
        await self.bot.close()
        os._exit(0)

    # ── Global command tree sync ────────────────────────────────────

    @app_commands.command(name="sync_commands", description="[OWNER] Force-resync all slash commands")
    @app_commands.default_permissions(administrator=True)
    async def sync_commands(self, interaction: discord.Interaction) -> None:
        if not self._is_owner(interaction):
            await interaction.response.send_message("Only the bot owner can use this command.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        self.bot.tree.clear_commands(guild=None)
        await self.bot.tree.sync(guild=None)
        logger.info("Global commands cleared by %s", interaction.user)

        for guild in self.bot.guilds:
            try:
                self.bot.tree.copy_global_to(guild=guild)
                await self.bot.tree.sync(guild=guild)
                logger.info("Synced to guild %s", guild.id)
            except discord.HTTPException as exc:
                logger.warning("Sync failed for guild %s: %s", guild.id, exc)

        await interaction.followup.send("\u2705 Slash commands synced across all guilds.", ephemeral=True)
