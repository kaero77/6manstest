import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.guild_store import GuildStore
from models.player_store import PlayerStore
from models.ranks import Rank
from services.tracker import tracker_key, tracker_url
from views.tracker import TrackerReview

BASE = "https://rocketleague.tracker.network/rocket-league/profile/"


class TrackerTests(unittest.TestCase):
    def test_profile_links(self):
        self.assertEqual(tracker_url(BASE + "steam/76561198012345678"), BASE + "steam/76561198012345678/overview")
        for platform in ("epic", "xbl", "psn"):
            link = BASE + platform + "/Test%20Player"
            self.assertEqual(tracker_url("<" + link + "/?a=1>"), link + "/overview")
            self.assertEqual(tracker_key(link), tracker_key(link.lower() + "/overview"))

    def test_invalid_links(self):
        for url in (BASE.replace(".network", ".network.example") + "epic/player",
                    BASE + "epic/..", BASE + "epic/%2Ffoo", BASE + "epic/%0A",
                    BASE + "epic/%252F", BASE + "fake/player", BASE + "steam/", BASE + "steam/vanity",
                    BASE + "steam/1234567890123456", BASE + "steam/123456789012345678"):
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
        self.cog.guild_store.tracker_cooldown.return_value = 0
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

    async def test_ranked_player_needs_staff_approved_identity(self):
        p = self.store.get(2)
        p.rank = Rank.A
        i = Mock(user=Mock(id=2), response=AsyncMock())
        self.cog._make_queued_player = Mock()
        for url, reviewer, name in [(None, None, None), (self.link, None, "Example"),
                                    (self.link, 2, "Example"), (self.link, 9, " "),
                                    (BASE + "steam/old-name", 9, "Old")]:
            p.tracker_url, p.tracker_verified_by, p.rl_name = url, reviewer, name
            await self.cog.handle_queue_join(i, 4)
            self.assertIn("/linktracker", i.response.send_message.await_args.args[0])
        self.cog._make_queued_player.assert_not_called()
        # Another user's obsolete vanity URL cannot prevent new approvals.
        self.store.verify_tracker(1, self.link, "Example", 1500, 9)

    async def test_queue_confirmation(self):
        interaction = Mock(user=Mock(id=1), channel_id=4, response=AsyncMock(), followup=AsyncMock())
        self.cog._make_queued_player = Mock(return_value=None)
        await self.cog.handle_queue_join(interaction, 4)
        self.cog._make_queued_player.assert_not_called()
        p = self.store.verify_tracker(1, self.link, "Example", 1500, 9)
        due = p.rl_name_confirmed_at + 14 * 86400
        with patch("time.time", return_value=due - 1):
            await self.cog.handle_queue_join(interaction, 4)
            self.cog._make_queued_player.assert_called_once()
        with patch("time.time", return_value=due):
            await self.cog.handle_queue_join(interaction, 4)
            view = interaction.response.send_message.await_args.kwargs["view"]
            await view.confirm.callback(interaction)
            self.assertEqual(self.cog._make_queued_player.call_count, 2)
        self.cog.store = PlayerStore(self.path)
        self.assertEqual(self.cog.store.get(1).rl_name_confirmed_at, due)
        with patch("time.time", return_value=due + 1):
            await self.cog.handle_queue_join(interaction, 4)
            self.assertEqual(self.cog._make_queued_player.call_count, 3)
        with patch("time.time", return_value=due + 14 * 86400):
            await self.cog.handle_queue_join(interaction, 4)
            view = interaction.response.send_message.await_args.kwargs["view"]
            await view.changed.callback(interaction)
            self.assertTrue(self.cog.store.get(1).pending_tracker_url)
            await self.cog.handle_queue_join(interaction, 4, confirmed=view.identity)
            self.assertEqual(self.cog._make_queued_player.call_count, 3)

    def staff_channel(self):
        guild = Mock(id=8)
        staff = Mock(spec=discord.TextChannel, id=12, guild=guild, send=AsyncMock())
        guild.get_channel.return_value = staff
        staff.permissions_for.side_effect = lambda who: discord.Permissions(
            view_channel=who != guild.default_role, send_messages=True, embed_links=True)
        self.cog.guild_store.tracker_channels.return_value = (11, 12)
        return guild, staff

    async def test_review_notice(self):
        guild, staff = self.staff_channel()
        result = await self.cog.submit_tracker(guild, 1, self.link)
        self.assertIn("notified", result)
        staff.send.assert_awaited_once()
        content = staff.send.await_args.kwargs["embed"].description
        self.assertIn("<@1>", content)
        self.assertIn(tracker_url(self.link), content)
        self.assertEqual(staff.send.await_args.kwargs["view"].children[0].label, "Review & approve")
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

    async def open_popup(self):
        guild, staff = self.staff_channel()
        guild.owner_id = 9
        guild.get_member.return_value = Mock(id=1, bot=False)
        self.cog.bot.user.id = 22
        self.cog._apply_rank_role = AsyncMock()
        await self.cog.submit_tracker(guild, 1, self.link)
        receipt = staff.send.await_args.kwargs
        self.cog.store = PlayerStore(self.path)
        message = Mock(embeds=[receipt["embed"]], author=Mock(id=22), edit=AsyncMock())
        action = Mock(guild=guild, user=Mock(id=9), channel_id=12, message=message,
                      response=AsyncMock(), followup=AsyncMock())
        view = TrackerReview(self.cog)
        self.assertTrue(view.is_persistent())
        await view.review.callback(action)
        modal = action.response.send_modal.await_args.args[0]
        self.assertEqual(modal.name_field.default, "example")
        modal.name_field._value = "Example"
        modal.rating._value = "1620"
        return action, modal, view

    async def test_designated_reviewer_and_role_revocation(self):
        action, modal, view = await self.open_popup()
        self.cog.guild_store.staff_role.return_value = 66
        action.user = Mock(spec=discord.Member, id=7, roles=[Mock(id=66)],
                           guild_permissions=discord.Permissions.none())
        await view.review.callback(action)
        self.assertEqual(action.response.send_modal.await_count, 2)
        action.user.roles = []
        await modal.on_submit(action)
        self.cog._apply_rank_role.assert_not_awaited()
        action.user.roles = [Mock(id=66)]
        await modal.on_submit(action)
        self.assertEqual(self.cog.store.get(1).tracker_verified_by, 7)
        self.assertEqual(self.cog.store.get(1).tracker_2v2_mmr, 1620)

    async def test_popup_approval_and_double_click(self):
        action, modal, _view = await self.open_popup()
        await modal.on_submit(action)
        profile = PlayerStore(self.path).get(1)
        self.assertEqual((profile.rl_name, profile.tracker_2v2_mmr), ("Example", 1620))
        self.assertIsNone(profile.pending_tracker_url)
        self.assertIsNone(action.message.edit.await_args.kwargs["view"])
        await modal.on_submit(action)
        self.cog._apply_rank_role.assert_awaited_once()

    async def test_stale_modal_and_permissions(self):
        action, modal, view = await self.open_popup()
        for uid in (1, 7):
            action.user.id = uid
            await view.review.callback(action)
            await modal.on_submit(action)
        action.response.send_modal.assert_awaited_once()
        action.user.id = 9
        action.channel_id = 11
        await modal.on_submit(action)
        action.channel_id = 12
        modal.rating._value = "3001"
        await modal.on_submit(action)
        modal.rating._value = "1200"
        await self.cog.submit_tracker(action.guild, 1, self.link)
        await modal.on_submit(action)
        self.cog._apply_rank_role.assert_not_awaited()
        self.assertTrue(self.cog.store.get(1).pending_tracker_url)

    async def test_cooldown_after_approval_restart_and_expiration(self):
        path = self.path.with_name("guilds.json")
        guild = Mock(id=8)
        self.cog.guild_store = GuildStore(path)
        self.cog.guild_store.set_tracker_cooldown(8, 60)
        self.cog.guild_store = GuildStore(path)
        await self.cog.submit_tracker(guild, 1, self.link)
        await self.cog.submit_tracker(guild, 1, self.link + "2")
        with patch("time.time", return_value=10000):
            self.store.verify_tracker(1, self.link + "2", "Name", 1600, 9, guild_id=8)
        self.cog.store = PlayerStore(self.path)
        with patch("time.time", return_value=13599):
            self.assertIn("<t:13600:R>", await self.cog.submit_tracker(guild, 1, self.link))
            self.assertIsNone(self.cog.store.get(1).pending_tracker_url)
            self.assertIsNone(self.cog.tracker_wait(7, 1))
            message = await self.cog.submit_tracker(guild, 1, self.link + "2", renamed=True)
            self.assertIn("Queuing paused", message)
            self.assertTrue(PlayerStore(self.path).get(1).pending_tracker_url)
        with patch("time.time", return_value=13600):
            self.assertIsNone(self.cog.tracker_wait(8, 1))
        self.cog.guild_store.set_tracker_cooldown(8, 0)
        with patch("time.time", return_value=10001):
            self.assertIsNone(self.cog.tracker_wait(8, 1))
