import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import discord
from discord import app_commands

from cogs.scrim import ScrimCog
from models.match_history import MatchHistoryStore, MatchResult
from queue_manager import QueueManager


class FeedbackReliabilityStoreTests(unittest.TestCase):
    def test_feedback_duplicate_guard_guild_isolation_and_atomic_review_audit(self):
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "queue.db"
            manager = QueueManager(Mock(), path)
            report_id = manager.submit_match_feedback("m1", 1, 7, "issue", "A clear problem report.")
            self.assertIsNotNone(report_id)
            self.assertIsNone(manager.submit_match_feedback("m1", 1, 7, "issue", "Another report."))
            self.assertEqual(manager.match_feedback_reports(2), [])
            self.assertEqual(manager.unreviewed_feedback_count(1), 1)
            self.assertTrue(manager.review_match_feedback(report_id, 1, 99))
            self.assertFalse(manager.review_match_feedback(report_id, 1, 99))
            self.assertEqual(manager.unreviewed_feedback_count(1), 0)
            audit = manager.moderation_actions("m1", 1)
            manager.close()

            restored = QueueManager(Mock(), path)
            reports = restored.match_feedback_reports(1, unreviewed_only=False)
            restored.close()

        self.assertEqual(audit[0]["action"], "feedback_reviewed")
        self.assertEqual(reports[0]["reviewed_by"], 99)

    def test_reliability_events_are_unique_and_guild_scoped(self):
        with tempfile.TemporaryDirectory() as tempdir:
            manager = QueueManager(Mock(), Path(tempdir) / "queue.db")
            self.assertTrue(manager.record_reliability_event(
                "m1", 1, 7, "declined_match", "Explicitly declined", actor_id=7
            ))
            self.assertFalse(manager.record_reliability_event(
                "m1", 1, 7, "declined_match", "Duplicate event", actor_id=7
            ))
            manager.record_reliability_event("m2", 1, 7, "missed_lobby", "Voice deadline")
            one = manager.reliability_summary(1, 7)
            two = manager.reliability_summary(2, 7)
            manager.close()

        self.assertEqual(one["declined_match"], 1)
        self.assertEqual(one["missed_lobby"], 1)
        self.assertEqual(len(one["events"]), 2)
        self.assertEqual(two["events"], [])


class FeedbackCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.cog = object.__new__(ScrimCog)
        self.cog.match_history = MatchHistoryStore(Path(self.tempdir.name) / "history.json")
        self.cog.match_history.add_result(MatchResult(
            "m1", 1, 10, "orange", 3, 0, players=[{"user_id": 7, "won": True, "delta": 10}]
        ))
        self.cog.queue_manager = QueueManager(Mock(), Path(self.tempdir.name) / "queue.db")
        self.interaction = MagicMock()
        self.interaction.guild = MagicMock(spec=discord.Guild, id=1, owner_id=99)
        self.interaction.user = MagicMock(spec=discord.Member, id=7)
        self.interaction.response.send_message = AsyncMock()

    def tearDown(self):
        self.cog.queue_manager.close()
        self.tempdir.cleanup()

    async def test_match_feedback_is_private_and_prevents_duplicate_submission(self):
        category = app_commands.Choice(name="Report an issue", value="issue")
        await ScrimCog.match_feedback.callback(self.cog, self.interaction, "M1", category, "The lobby closed too early.")
        first = self.interaction.response.send_message.await_args
        self.assertTrue(first.kwargs["ephemeral"])
        self.assertIn("sent to staff", first.args[0])

        await ScrimCog.match_feedback.callback(self.cog, self.interaction, "m1", category, "Another report here.")
        self.assertIn("already sent", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.queue_manager.unreviewed_feedback_count(1), 1)

    async def test_only_participants_can_submit_feedback_for_their_server_match(self):
        self.interaction.user.id = 8
        await ScrimCog.match_feedback.callback(
            self.cog, self.interaction, "m1",
            app_commands.Choice(name="General feedback", value="feedback"),
            "The match flow was clear.",
        )
        self.assertIn("Only players", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.queue_manager.unreviewed_feedback_count(1), 0)

    async def test_staff_can_review_report_and_reliability_privately(self):
        report_id = self.cog.queue_manager.submit_match_feedback(
            "m1", 1, 7, "feedback", "The match flow was clear."
        )
        self.interaction.user.guild_permissions.administrator = True
        await ScrimCog.feedback_review.callback(self.cog, self.interaction, report_id)
        self.assertIn("marked reviewed", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.queue_manager.unreviewed_feedback_count(1), 0)
        self.assertEqual(self.cog.queue_manager.moderation_actions("m1", 1)[0]["action"], "feedback_reviewed")

        self.cog.queue_manager.record_reliability_event(
            "m1", 1, 7, "missed_lobby", "Voice deadline was missed."
        )
        target = MagicMock(spec=discord.Member, id=7, display_name="Player")
        await ScrimCog.reliability.callback(self.cog, self.interaction, target)
        kwargs = self.interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("Missed lobby: **1**", kwargs["embed"].description)

    async def test_feedback_review_and_reliability_are_staff_only(self):
        self.interaction.user.guild_permissions.administrator = False
        report_id = self.cog.queue_manager.submit_match_feedback(
            "m1", 1, 7, "issue", "The match flow failed."
        )
        await ScrimCog.feedback_review.callback(self.cog, self.interaction, report_id)
        self.assertIn("Only server admins", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.queue_manager.unreviewed_feedback_count(1), 1)

        await ScrimCog.reliability.callback(self.cog, self.interaction, MagicMock(id=7, display_name="Player"))
        self.assertIn("Only server admins", self.interaction.response.send_message.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
