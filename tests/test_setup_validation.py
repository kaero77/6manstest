from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services import setup_validation


class FakeTextChannel:
    mention = "<#123>"

    def __init__(self, **permissions: bool) -> None:
        self.channel_permissions = SimpleNamespace(**permissions)

    def permissions_for(self, _member):
        return self.channel_permissions


class FakeCategoryChannel:
    pass


class SetupValidationTests(unittest.TestCase):
    def _validate(self, *, channel_permissions: dict, guild_permissions: dict, member_intent: bool, voice_intent: bool):
        channel = FakeTextChannel(**channel_permissions)
        member = SimpleNamespace(
            guild_permissions=SimpleNamespace(**guild_permissions),
            top_role=SimpleNamespace(),
        )
        guild = SimpleNamespace(
            id=456,
            get_channel=lambda channel_id: channel if channel_id == 123 else None,
            get_role=lambda _role_id: None,
        )
        guild_store = SimpleNamespace(
            get_scrim_category=lambda _guild_id: None,
            all_rank_roles=lambda _guild_id: {},
        )
        config = SimpleNamespace(bot_channel_id=123)
        with (
            patch.object(setup_validation.discord, "TextChannel", FakeTextChannel),
            patch.object(setup_validation.discord, "CategoryChannel", FakeCategoryChannel),
        ):
            return setup_validation.validate_guild_setup(
                guild,
                member,
                config,
                guild_store,
                member_intent=member_intent,
                voice_state_intent=voice_intent,
            )

    def test_reports_ready_channel_permissions_and_intents(self) -> None:
        checks = self._validate(
            channel_permissions={
                "view_channel": True,
                "send_messages": True,
                "embed_links": True,
                "read_message_history": True,
            },
            guild_permissions={"manage_channels": True, "move_members": True},
            member_intent=True,
            voice_intent=True,
        )

        by_label = {check.label: check for check in checks}
        self.assertEqual(by_label["Allowed bot channel"].status, "PASS")
        self.assertEqual(by_label["Bot channel permissions"].status, "PASS")
        self.assertEqual(by_label["Create and clean up scrim channels"].status, "PASS")
        self.assertEqual(by_label["Move players into team voice"].status, "PASS")
        self.assertEqual(by_label["Server Members Intent"].status, "PASS")
        self.assertEqual(by_label["Voice state tracking"].status, "PASS")

    def test_reports_exact_fixes_for_missing_permissions_and_intents(self) -> None:
        checks = self._validate(
            channel_permissions={"view_channel": False, "send_messages": False},
            guild_permissions={"manage_channels": False, "move_members": False},
            member_intent=False,
            voice_intent=False,
        )

        by_label = {check.label: check for check in checks}
        self.assertEqual(by_label["Bot channel permissions"].status, "FAIL")
        self.assertIn("Grant the bot view_channel, send_messages", by_label["Bot channel permissions"].detail)
        self.assertIn("Manage Channels", by_label["Create and clean up scrim channels"].detail)
        self.assertIn("Move Members", by_label["Move players into team voice"].detail)
        self.assertIn("Discord Developer Portal", by_label["Server Members Intent"].detail)
        self.assertIn("voice_states", by_label["Voice state tracking"].detail)

    def test_reports_rank_role_permission_and_hierarchy_setup(self) -> None:
        channel = FakeTextChannel(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
        )
        role_store = SimpleNamespace(
            get_scrim_category=lambda _guild_id: None,
            all_rank_roles=lambda _guild_id: {"A": 999},
        )
        guild = SimpleNamespace(
            id=456,
            get_channel=lambda channel_id: channel if channel_id == 123 else None,
            get_role=lambda _role_id: None,
        )
        member = SimpleNamespace(
            guild_permissions=SimpleNamespace(
                manage_channels=True, move_members=True, manage_roles=False
            ),
            top_role=SimpleNamespace(),
        )
        checks = setup_validation.validate_guild_setup(
            guild,
            member,
            SimpleNamespace(bot_channel_id=123),
            role_store,
            member_intent=True,
            voice_state_intent=True,
        )

        by_label = {check.label: check for check in checks}
        self.assertEqual(by_label["Rank role hierarchy"].status, "FAIL")
        self.assertIn("Manage Roles", by_label["Rank role hierarchy"].detail)
        self.assertIn("re-link it", by_label["Rank role hierarchy"].detail)


if __name__ == "__main__":
    unittest.main()
