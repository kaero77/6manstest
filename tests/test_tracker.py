import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.player_store import PlayerStore
from models.ranks import Rank
from services.tracker import tracker_key, tracker_url

BASE = "https://rocketleague.tracker.network/rocket-league/profile/"


class TrackerTests(unittest.TestCase):
    def test_profile_links(self):
        for platform in ("steam", "epic", "xbl", "psn"):
            link = BASE + platform + "/Test%20Player"
            self.assertEqual(tracker_url("<" + link + "/?a=1>"), link + "/overview")
            self.assertEqual(tracker_key(link), tracker_key(link.lower() + "/overview"))

    def test_invalid_links(self):
        for url in (BASE.replace(".network", ".network.example") + "epic/player",
                    BASE + "epic/..", BASE + "epic/%2Ffoo", BASE + "epic/%0A",
                    BASE + "epic/%252F", BASE + "fake/player", BASE + "steam/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                tracker_url(url)


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "players.json"
        self.store = PlayerStore(self.path)
        self.link = BASE + "epic/example"
        self.store.submit_tracker(1, self.link)
        self.cog = object.__new__(ScrimCog)
        self.cog.store = self.store
        self.cog.channels = Mock()
        self.cog.channels.user_in_active_match.return_value = False
        self.cog.channels.user_queued_channel.return_value = None
        self.cog.guild_store = Mock()
        self.cog.guild_store.tracker_channels.return_value = (None, None)
        self.cog.bot = Mock()
        self.cog.bot.get_channel.return_value = Mock(spec=discord.TextChannel, guild=Mock(id=8))

    def test_placement_and_rename(self):
        p = self.store.verify_tracker(1, self.link, "Example", 1400, 9)
        self.assertEqual(p.rank, Rank.C)
        p.scrim_mmr = 1450
        p.wins = 5
        self.store.submit_tracker(1, self.link)
        self.store.verify_tracker(1, self.link, "New", 1800, 9)
        p = PlayerStore(self.path).get(1)
        self.assertEqual((p.rl_name, p.rank, p.scrim_mmr, p.wins), ("New", Rank.C, 1450, 5))
        self.assertEqual((p.tracker_verified_by, p.tracker_2v2_mmr), (9, 1800))

    def test_stale_self_and_duplicate(self):
        with self.assertRaises(ValueError):
            self.store.verify_tracker(1, self.link, "Example", 1500, 1)
        with self.assertRaises(ValueError):
            self.store.verify_tracker(1, self.link + "2", "Example", 1500, 9)
        other = BASE + "epic/Example"
        self.store.submit_tracker(2, other)
        self.store.verify_tracker(1, self.link, "Example", 1500, 9)
        with self.assertRaises(ValueError):
            self.store.verify_tracker(2, other, "Example", 1500, 9)

    def test_failed_save(self):
        with patch.object(self.store, "_save", side_effect=OSError), self.assertRaises(OSError):
            self.store.verify_tracker(1, self.link, "Example", 1500, 9)
        self.assertEqual(self.store.get(1), PlayerStore(self.path).get(1))

    async def test_queue_confirmation(self):
        interaction = Mock(user=Mock(id=1), channel_id=4, response=AsyncMock(), followup=AsyncMock())
        self.cog._make_queued_player = Mock(return_value=None)
        await self.cog.handle_queue_join(interaction, 4)
        self.cog._make_queued_player.assert_not_called()
        p = self.store.verify_tracker(1, self.link, "Example", 1500, 9)
        await self.cog.handle_queue_join(interaction, 4)
        view = interaction.response.send_message.await_args.kwargs["view"]
        await view.confirm.callback(interaction)
        self.cog._make_queued_player.assert_called_once()
        await self.cog.handle_queue_join(interaction, 4)
        view = interaction.response.send_message.await_args.kwargs["view"]
        await view.changed.callback(interaction)
        self.assertTrue(p.pending_tracker_url)
        await self.cog.handle_queue_join(interaction, 4, confirmed=view.identity)
        self.cog._make_queued_player.assert_called_once()

    def staff_channel(self):
        guild = Mock(id=8)
        staff = Mock(spec=discord.TextChannel, id=12, guild=guild, send=AsyncMock())
        guild.get_channel.return_value = staff
        staff.permissions_for.side_effect = lambda who: discord.Permissions(
            view_channel=who != guild.default_role, send_messages=True)
        self.cog.guild_store.tracker_channels.return_value = (11, 12)
        return guild, staff

    async def test_review_notice(self):
        guild, staff = self.staff_channel()
        result = await self.cog.submit_tracker(guild, 1, self.link)
        self.assertIn("notified", result)
        staff.send.assert_awaited_once()
        content = staff.send.await_args.kwargs["content"]
        self.assertIn("<@1>", content)
        self.assertIn(tracker_url(self.link), content)
        self.assertIn("/verifytracker", content)
        await self.cog.submit_tracker(guild, 1, "invalid")
        staff.send.assert_awaited_once()

    async def test_review_delivery_failure_and_privacy(self):
        guild, staff = self.staff_channel()
        staff.send.side_effect = discord.Forbidden(Mock(status=403, reason="Forbidden"), "denied")
        with self.assertLogs(level="ERROR"):
            result = await self.cog.submit_tracker(guild, 2, self.link)
        self.assertIn("could not be notified", result)
        self.assertEqual(PlayerStore(self.path).get(2).pending_tracker_url, tracker_url(self.link))
        staff.permissions_for.side_effect = None
        staff.permissions_for.return_value = discord.Permissions.all()
        result = await self.cog.submit_tracker(guild, 2, self.link)
        self.assertIn("could not be notified", result)
        staff.send.assert_awaited_once()

    async def test_setup_rejects_public_staff_channel(self):
        guild, staff = self.staff_channel()
        players = Mock(spec=discord.TextChannel, id=11, guild=guild)
        interaction = Mock(guild=guild, response=AsyncMock())
        self.cog.channels.find_match_in_channel.return_value = None
        setup = ScrimCog.setup_trackerchannels.callback
        await setup(self.cog, interaction, players, staff)
        self.cog.guild_store.set_tracker_channels.assert_called_once_with(8, 11, 12)
        staff.permissions_for.side_effect = None
        staff.permissions_for.return_value = discord.Permissions.all()
        await setup(self.cog, interaction, players, staff)
        self.cog.guild_store.set_tracker_channels.assert_called_once()

    async def test_disabled_channel(self):
        ctx = Mock(channel=Mock(spec=discord.TextChannel, id=4), reply=AsyncMock())
        self.cog.guild_store.is_scrim_channel.return_value = False
        await ScrimCog.prefix_rankcheck.callback(self.cog, ctx, link=self.link)
        ctx.reply.assert_not_awaited()
