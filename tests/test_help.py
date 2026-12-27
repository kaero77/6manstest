import unittest
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from views.help import HelpView, help_embed


class HelpUiTests(unittest.IsolatedAsyncioTestCase):
    def test_help_topics_cover_start_queue_match_rank_and_staff(self):
        self.assertIn("/register", help_embed("start").description)
        self.assertIn("wait times", help_embed("queue").description)
        self.assertNotIn("My Queue Status", help_embed("queue").description)
        self.assertIn("best-of-five", help_embed("match").description)
        self.assertIn("/leaderboard", help_embed("rank").description)
        self.assertIn("/season", help_embed("rank").description)
        self.assertIn("/setup validate", help_embed("staff", is_staff=True).description)
        self.assertNotIn("/setup validate", help_embed("staff", is_staff=False).description)

    def test_queue_commands_exclude_party_invites(self):
        from cogs.scrim import ScrimCog
        commands = {cmd.name for cmd in ScrimCog.__cog_app_commands__}
        self.assertNotIn("party", commands)
        self.assertTrue({"join", "leave", "queue"} <= commands)
        self.assertNotIn("/party", help_embed("queue").description)

    def test_queue_status_command_is_not_registered(self):
        from cogs.scrim import ScrimCog

        self.assertFalse(hasattr(ScrimCog, "handle_my_queue_status"))

    def test_staff_topic_is_not_offered_to_players(self):
        view = HelpView(is_staff=False)
        self.assertNotIn("staff", [option.value for option in view.children[0].options])

    async def test_select_changes_embed_and_keeps_navigation(self):
        view = HelpView(is_staff=True)
        select = view.children[0]
        interaction = Mock(response=Mock(edit_message=AsyncMock()))

        with patch.object(type(select), "values", new_callable=PropertyMock, return_value=["queue"]):
            await select.callback(interaction)

        interaction.response.edit_message.assert_awaited_once()
        kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIn("Queue", kwargs["embed"].title)
        self.assertIs(kwargs["view"], view)
        self.assertEqual([option.value for option in select.options if option.default], ["queue"])

    async def test_expired_help_view_explains_how_to_reopen(self):
        view = HelpView(is_staff=False)
        interaction = Mock(edit_original_response=AsyncMock())
        view.command_interaction = interaction

        await view.on_timeout()

        interaction.edit_original_response.assert_awaited_once()
        self.assertIn("run `/help`", interaction.edit_original_response.await_args.kwargs["content"].lower())
