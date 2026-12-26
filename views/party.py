import discord


class PartyInvite(discord.ui.View):
    def __init__(self, cog, members):
        super().__init__(timeout=90)
        self.cog = cog
        self.ids = [m.id for m in members]
        self.accepted = {self.ids[0]}

    def summary(self):
        players = " ".join(f"<@{uid}>" for uid in self.ids)
        return (f"{players} Party invite ({len(self.accepted)}/{len(self.ids)} accepted). "
                "Accept within 90 seconds. Leaving removes the entire party from the queue.")

    async def interaction_check(self, interaction):
        if interaction.user.id in self.ids and not self.is_finished():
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
            await interaction.response.edit_message(content=self.summary(), view=self)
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
        if error:
            await interaction.response.edit_message(content=error, view=None)
            return
        if self.cog.channels.get_queue(cid).is_full():
            await self.cog._open_queue(interaction, interaction.channel)
            await interaction.message.edit(content="Party accepted.", view=None)
        else:
            await interaction.response.edit_message(content="Party queued together.", view=None)
            await self.cog._refresh_panel(cid)
