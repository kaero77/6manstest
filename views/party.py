import logging
import sqlite3
import time

import discord

logger = logging.getLogger(__name__)


class PartyInvite(discord.ui.View):
    def __init__(self, cog, members):
        super().__init__(timeout=90)
        self.deadline = time.monotonic() + 90
        self.origin = None
        self.cog = cog
        self.ids = [m.id for m in members]
        self.accepted = {self.ids[0]}

    def summary(self):
        players = " ".join(f"<@{uid}>" for uid in self.ids)
        return (f"{players} Party invite. Everyone must accept. "
                "Accept within 90 seconds. Leaving removes the entire party from the queue.")

    async def on_timeout(self):
        if self.origin is None:
            return
        try:
            await self.origin.edit_original_response(content="Party invitation expired.", view=None)
        except discord.HTTPException:
            logger.exception("Could not close expired party invitation")

    async def interaction_check(self, interaction):
        remaining = self.deadline - time.monotonic()
        if remaining > 0 and interaction.user.id in self.ids and not self.is_finished():
            # discord.py restarts the view timeout after each accepted interaction.
            self.timeout = remaining
            return True
        await interaction.response.send_message("This invitation is unavailable to you.", ephemeral=True)
        return False

    @discord.ui.button(label="Decline / cancel", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Party invitation cancelled.", view=None)

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction, button):
        if interaction.user.id in self.accepted:
            await interaction.response.send_message("You already accepted.", ephemeral=True)
            return
        self.accepted.add(interaction.user.id)
        if len(self.accepted) < len(self.ids):
            await interaction.response.send_message("Accepted. Waiting for the remaining teammate.", ephemeral=True)
            return
        self.stop()
        cid = interaction.channel_id
        members = [interaction.guild.get_member(uid) for uid in self.ids]
        players = [self.cog._make_queued_player(m) for m in members if m and m.permissions_in(interaction.channel).view_channel]
        if not self.cog._require_scrim_channel(interaction) or cid in self.cog._opening:
            error = "Queue temporarily unavailable."
        elif len(players) != len(self.ids) or None in players:
            error = "Everyone needs a rank and access to this queue."
        else:
            error = self.cog.channels.join_party(cid, players)
        if not error and self.cog.queue_manager:
            try:
                self.cog.queue_manager.save_queue_roster(cid, self.cog.channels.get_queue(cid).list_players())
            except sqlite3.Error:
                logger.exception("Could not persist party queue in %s", cid)
                for player in players:
                    self.cog.channels.leave(cid, player.user_id)
                error = "Queue storage is unavailable. Your party was not queued; please try again shortly."
        if error:
            await interaction.response.edit_message(content=error, view=None)
            return
        if self.cog.channels.get_queue(cid).is_full():
            await self.cog._open_queue(interaction, interaction.channel)
            await interaction.message.edit(content="Party accepted.", view=None)
        else:
            await interaction.response.edit_message(content="Party queued together.", view=None)
            await self.cog._refresh_panel(cid)
