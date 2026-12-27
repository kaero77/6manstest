"""Small interactive staff-only dashboard controls."""

import discord


class StaffOverviewView(discord.ui.View):
    def __init__(self, cog) -> None:
        super().__init__(timeout=300)
        self.cog = cog

    @discord.ui.button(label="Refresh overview", style=discord.ButtonStyle.secondary, emoji="🔄")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_staff_overview_refresh(interaction)
