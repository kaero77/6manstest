import discord


class ConfirmName(discord.ui.View):
    def __init__(self, cog, uid, channel_id, identity):
        super().__init__(timeout=90)
        self.cog = cog
        self.uid = uid
        self.channel_id = channel_id
        self.identity = identity

    async def interaction_check(self, interaction):
        return interaction.user.id == self.uid and interaction.channel_id == self.channel_id

    @discord.ui.button(label="Name unchanged - join", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        self.stop()
        await self.cog.handle_queue_join(interaction, self.channel_id, confirmed=self.identity)

    @discord.ui.button(label="Name changed")
    async def changed(self, interaction, button):
        self.stop()
        profile = self.cog.store.get(self.uid)
        if (profile.tracker_url, profile.rl_name) != self.identity or profile.pending_tracker_url:
            message = "Check your latest /profile before continuing."
        elif not self.cog.guild_store.is_scrim_channel(interaction.guild_id, self.channel_id):
            message = "This queue is disabled."
        else:
            await interaction.response.defer(ephemeral=True)
            message = await self.cog.submit_tracker(interaction.guild, self.uid, profile.tracker_url, renamed=True)
            await interaction.followup.send(message, ephemeral=True)
            return
        await interaction.response.send_message(message, ephemeral=True)
