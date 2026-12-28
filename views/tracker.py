import re
from urllib.parse import unquote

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
            message = await self.cog.submit_tracker(interaction.guild, self.uid, profile.tracker_url, renamed=True, source_id=self.channel_id)
            await interaction.followup.send(message, ephemeral=True)
            return
        await interaction.response.send_message(message, ephemeral=True)


class TrackerApproval(discord.ui.Modal, title="Approve Rocket League profile"):
    name_field = discord.ui.TextInput(label="Confirmed Rocket League name", max_length=64)
    rating = discord.ui.TextInput(label="Current ranked 2v2 MMR", placeholder="Example 1450", max_length=4)

    def __init__(self, cog, uid, token, link, message):
        super().__init__(timeout=300)
        self.cog = cog
        self.uid = uid
        self.token = token
        self.link = link
        self.review_message = message
        # A Steam identifier can be numeric and is not necessarily a display name.
        if "/profile/epic/" in link:
            self.name_field.default = unquote(link.split("/")[-2])

    async def on_submit(self, interaction):
        value = self.rating.value.strip()
        if not re.fullmatch(r"[0-9]{1,4}", value) or int(value) > 3000:
            await interaction.response.send_message(
                "Enter a whole number from 0 to 3000. Reopen the review to retry.", ephemeral=True)
            return
        player = self.cog.review_player(interaction, self.uid, self.token)
        if player is None:
            await interaction.response.send_message("Review expired or access denied.", ephemeral=True)
            return
        await self.cog.approve_tracker(interaction, player, self.link, self.name_field.value,
                                       int(value), review_message=self.review_message)


class TrackerReview(discord.ui.View):
    def __init__(self, cog, url=None):
        super().__init__(timeout=None)
        self.cog = cog
        if url and len(url) <= 512:
            self.add_item(discord.ui.Button(label="Open Tracker", url=url))

    @discord.ui.button(label="Review & approve", style=discord.ButtonStyle.success,
                       custom_id="tracker:review:v1")
    async def review(self, interaction, button):
        message = interaction.message
        footer = message.embeds[0].footer.text if message and message.embeds else None
        match = re.fullmatch(r"Review ([0-9]{1,20}) / ([a-f0-9]{16})", footer or "")
        if match and message.author.id == self.cog.bot.user.id:
            uid, token = int(match[1]), match[2]
            if interaction.user.id == uid:
                await interaction.response.send_message(
                    "You cannot approve your own Tracker. Ask another staff member to review it.", ephemeral=True)
                return
            player = self.cog.review_player(interaction, uid, token)
            if player is not None:
                link = self.cog.store.get(uid).pending_tracker_url
                await interaction.response.send_modal(TrackerApproval(self.cog, uid, token, link, message))
                return
        await interaction.response.send_message(
            "Review unavailable. Check your staff role and open the latest submission in the review channel.",
            ephemeral=True)
