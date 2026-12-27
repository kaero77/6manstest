"""Small interactive staff-only dashboard controls."""

import discord


class StaffOverviewView(discord.ui.View):
    def __init__(self, cog) -> None:
        super().__init__(timeout=300)
        self.cog = cog

    @discord.ui.button(label="Refresh overview", style=discord.ButtonStyle.secondary, emoji="🔄")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_staff_overview_refresh(interaction)

    async def on_timeout(self) -> None:
        interaction = getattr(self, "command_interaction", None)
        if interaction is None:
            return
        try:
            await interaction.edit_original_response(
                content="This staff overview expired. Run `/staffoverview` to reopen it.", embed=None, view=None
            )
        except discord.HTTPException:
            pass


class StaffActionConfirmView(discord.ui.View):
    def __init__(self, cog, action: str, payload: dict, requester_id: int) -> None:
        super().__init__(timeout=90)
        self.cog = cog
        self.action = action
        self.payload = payload
        self.requester_id = requester_id
        self.command_interaction = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.requester_id:
            return True
        await interaction.response.send_message("Only the admin who started this action can confirm it.", ephemeral=True)
        return False

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_staff_confirmation(interaction, self.action, self.payload)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Action cancelled.", embed=None, view=None)

    async def on_timeout(self) -> None:
        if self.command_interaction is None:
            return
        try:
            await self.command_interaction.edit_original_response(
                content="Confirmation expired. Run the command again if you still need it.",
                embed=None,
                view=None,
            )
        except discord.HTTPException:
            pass
