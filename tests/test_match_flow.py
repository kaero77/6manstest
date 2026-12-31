import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.guild_store import GuildStore
from models.match import ActiveMatch, MatchState
from models.match_history import MatchHistoryStore
from models.player_store import PlayerStore
from models.ranks import Rank
from queue_manager import QueueManager
from views.queue_panel import QueuePanelView


class MatchFlow(IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.guild = MagicMock(spec=discord.Guild, id=100)
        self.queue = MagicMock(spec=discord.TextChannel, id=10, guild=self.guild)
        self.queue.name = "queue"
        self.chat = MagicMock(spec=discord.TextChannel, id=11, guild=self.guild)
        self.chat.get_partial_message.return_value.edit = AsyncMock()
        self.lobby, self.orange, self.blue = [
            MagicMock(spec=discord.VoiceChannel, id=i, guild=self.guild) for i in (12, 13, 14)]
        self.lobby.members = []
        self.guild.create_text_channel.return_value = self.chat
        self.guild.create_voice_channel.side_effect = [self.lobby, self.orange, self.blue]
        channels = [self.queue, self.chat, self.lobby, self.orange, self.blue]
        self.guild.get_channel.side_effect = {ch.id: ch for ch in channels}.get
        self.members = [MagicMock(spec=discord.Member, id=i, guild=self.guild) for i in range(1, 7)]
        self.guild.get_member.side_effect = {m.id: m for m in self.members}.get
        players = PlayerStore(root / "players.json")
        settings = GuildStore(root / "guilds.json")
        settings.add_scrim_channel(100, 10)
        bot = Mock()
        bot.get_channel = self.guild.get_channel
        with patch("cogs.scrim.MatchHistoryStore", return_value=MatchHistoryStore(root / "history.json")):
            self.cog = ScrimCog(bot, Mock(queue_size=6, bot_channel_id=10), players, settings, Mock())
        self.cog.queue_manager = QueueManager(self.cog, root / "queue_manager.db")
        self.addCleanup(self.cog.queue_manager.close)
        self.archive = self.cog.queue_manager.series_archive()
        self.cog.match_history.attach_archive(self.archive)
        self.cog.queue_manager.refresh_panel = AsyncMock(return_value=False)
        self.cog.rank_roles_store.find_tier.return_value = None
        self.cog.rank_roles_store.all_tier_role_ids.return_value = set()
        for m in self.members:
            m.display_name = str(m.id)
            m.roles = []
            players.rank_check(m.id, 1800, Rank.A)
            profile = players.get(m.id)
            profile.tracker_url = f"https://rocketleague.tracker.network/rocket-league/profile/epic/Test{m.id}/overview"
            profile.tracker_verified_by = 99
            profile.rl_name = f"Test{m.id}"
            profile.rl_name_confirmed_at = int(time.time())

    async def asyncTearDown(self):
        tasks = list(self.cog._timeout_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def click(self, member, channel):
        return Mock(user=member, channel=channel, channel_id=channel.id, guild=self.guild,
                    response=AsyncMock(is_done=Mock(return_value=True)), followup=AsyncMock())

    async def ready(self):
        panel = QueuePanelView(self.cog, 10)
        for member in self.members:
            await panel.children[0].callback(self.click(member, self.queue))
        match, = self.cog.channels.all_active_matches()
        self.assertEqual(match.state, MatchState.LOBBY_WAIT)
        for member in self.members:
            member.voice.channel = self.lobby
            self.lobby.members.append(member)
            await self.cog.on_voice_state_update(member, Mock(channel=None), member.voice)
        self.assertEqual(match.state, MatchState.TEAM_SELECT)
        return match

    async def test_normal_queue_join_confirms_privately_without_public_chat(self):
        panel = QueuePanelView(self.cog, 10)
        interaction = self.click(self.members[0], self.queue)

        await panel.children[0].callback(interaction)

        sent = interaction.response.send_message.await_args
        self.assertTrue(sent.kwargs["ephemeral"])
        self.assertIn("#1 of 6", sent.args[0])
        self.queue.send.assert_not_awaited()

    async def choose_balance(self):
        vote = self.chat.send.await_args.kwargs["view"]
        for member in self.members[:4]:
            await vote.vote_balance.callback(self.click(member, self.chat))

    async def test_match_controls_are_private_and_linked_from_queue(self):
        match = await self.ready()
        self.assertEqual(match.text_channel_id, self.chat.id)
        for member in self.members:
            member.send.assert_awaited_once()
            dm = member.send.await_args.kwargs
            self.assertIn("Your 6 Mans match is ready", dm["embed"].description)
            button, = dm["view"].children
            self.assertEqual(button.label, "Join Match Voice")
            self.assertEqual(button.url, f"https://discord.com/channels/{self.guild.id}/{self.lobby.id}")
        overwrites = self.guild.create_text_channel.await_args.kwargs["overwrites"]
        self.assertFalse(overwrites[self.guild.default_role].view_channel)
        for member in self.members:
            self.assertTrue(overwrites[discord.Object(id=member.id)].view_channel)
        self.assertIn("<#11>", self.queue.send.await_args.kwargs["content"])
        self.assertFalse(any("embed" in call.kwargs for call in self.queue.send.await_args_list))
        self.assertIsNone(match.private_match_name)
        self.assertIsNone(match.private_match_password)
        for call in self.chat.send.await_args_list:
            self.assertNotIn("Password", call.kwargs["embed"].description)
        self.assertIn(11, self.cog.queue_manager.interrupted_matches()[0]["channel_ids"])
        for call in self.chat.send.await_args_list:
            view = call.kwargs["view"]
            self.assertTrue(await view.interaction_check(self.click(self.members[0], self.chat)))
            self.assertFalse(await view.interaction_check(self.click(self.members[0], self.queue)))

    async def test_blocked_match_ready_dm_does_not_cancel_lobby(self):
        self.members[0].send.side_effect = discord.Forbidden(Mock(status=403, reason="DMs disabled"), "blocked")

        match = await self.ready()

        self.assertEqual(match.text_channel_id, self.chat.id)
        self.assertEqual(self.cog.channels.get_match(match.match_id), match)
        self.members[0].send.assert_awaited_once()
        for member in self.members[1:]:
            member.send.assert_awaited_once()
        self.assertIn(f"<#{self.chat.id}>", self.queue.send.await_args.kwargs["content"])

    async def test_private_info_follows_team_selection_and_uses_queue_rank(self):
        self.cog.guild_store.set_channel_rank_link(100, 10, 90)
        self.cog.guild_store.set_rank_role(100, Rank.A, 90)
        match = await self.ready()
        with patch("cogs.scrim.secrets.randbelow", return_value=7):
            await self.choose_balance()
        self.assertEqual(match.private_match_name, "A0007")
        self.assertEqual(match.private_match_password, "A0007")
        embeds = [call.kwargs["embed"] for call in self.chat.send.await_args_list]
        self.assertIn("Teams Locked", embeds[-3].title)
        self.assertIn("Private Match Info", embeds[-2].title)
        self.assertEqual(embeds[-2].description.count("A0007"), 2)
        self.assertIn("Orange creates", embeds[-2].description)
        self.assertIn("Series Winner", embeds[-1].title)
        self.assertNotIn("A0007", str(self.queue.send.await_args_list))

    async def test_same_random_draw_across_three_live_queues(self):
        matches = [ActiveMatch(str(i), i, [], channel_prefix="rank-x") for i in (10, 20, 30)]
        for match in matches:
            self.cog.channels.store_match(match)

        async def start(match):
            await asyncio.sleep(0)
            self.cog._reserve_match_code(self.guild, match)
            await asyncio.sleep(0)
            self.cog._reserve_match_code(self.guild, match)

        with patch("cogs.scrim.secrets.randbelow", return_value=42) as draw:
            await asyncio.gather(*(start(match) for match in matches))
        self.assertEqual([c.args[0] for c in draw.call_args_list], [10000, 9999, 9998])
        self.assertEqual({m.private_match_name for m in matches}, {"X0042", "X0043", "X0044"})
        for match in matches:
            self.assertEqual(match.private_match_password, match.private_match_name)

    async def test_rank_role_and_unlinked_queue_fallbacks(self):
        match = await self.ready()
        self.assertEqual(self.cog._queue_prefix(self.guild, match), "A")
        match.players[0].rank = Rank.B
        self.assertEqual(self.cog._queue_prefix(self.guild, match), "Q")
        match.channel_prefix = "rank-d-queue"
        self.assertEqual(self.cog._queue_prefix(self.guild, match), "D")
        self.cog.guild_store.set_channel_rank_link(100, 10, 91)
        self.guild.get_role.return_value.name = "Rank X"
        self.assertEqual(self.cog._queue_prefix(self.guild, match), "X")

    async def test_voice_events_refresh_lobby_roster_and_close_old_controls(self):
        panel = QueuePanelView(self.cog, 10)
        for member in self.members:
            await panel.children[0].callback(self.click(member, self.queue))
        message = self.chat.get_partial_message.return_value

        first = self.members[0]
        first.voice.channel = self.lobby
        self.lobby.members.append(first)
        await self.cog.on_voice_state_update(first, Mock(channel=None), first.voice)

        partial_update = message.edit.await_args
        voice_status = next(field.value for field in partial_update.kwargs["embed"].fields if field.name == "VOICE CHECK")
        self.assertIn("**1 / 6 checked in**", voice_status)
        self.assertIsNotNone(partial_update.kwargs["view"])

        for member in self.members[1:]:
            member.voice.channel = self.lobby
            self.lobby.members.append(member)
            await self.cog.on_voice_state_update(member, Mock(channel=None), member.voice)

        final_update = message.edit.await_args
        voice_status = next(field.value for field in final_update.kwargs["embed"].fields if field.name == "VOICE CHECK")
        self.assertIn("**6 / 6 checked in**", voice_status)
        self.assertIsNone(final_update.kwargs["view"])

    async def test_vote_deadline_survives_changes_and_closes_on_majority(self):
        await self.ready()
        sent = self.chat.send.await_args.kwargs
        view = sent["view"]
        stamp = f"<t:{view.deadline}:R>"
        self.assertIn("# ", sent["content"])
        self.assertIn(stamp, sent["content"])
        self.assertIn(f"<t:{view.deadline}:T>", sent["embed"].description.splitlines()[0])
        click = self.click(self.members[0], self.chat)
        for button in (view.vote_captains, view.vote_randomize):
            await button.callback(click)
            self.assertIn(stamp, click.response.edit_message.await_args.kwargs["embed"].description)
        for member in self.members[1:4]:
            click = self.click(member, self.chat)
            await view.vote_randomize.callback(click)
        closed = click.response.edit_message.await_args.kwargs
        self.assertIsNone(closed["view"])
        self.assertIsNone(closed["content"])
        self.assertNotIn(stamp, closed["embed"].description)
        self.assertIn("Randomize", closed["embed"].description)

    async def test_expired_vote_rejects_late_click_and_randomizes(self):
        match = await self.ready()
        self.cog._cancel_timeout(match.match_id)
        view = self.chat.send.await_args.kwargs["view"]
        view.deadline = 0
        click = self.click(self.members[0], self.chat)
        await view.vote_balance.callback(click)
        self.assertFalse(match.team_votes)
        message = AsyncMock()
        await self.cog._team_select_timeout(self.guild, match.match_id, view, message)
        self.assertIn("No majority", message.edit.await_args.kwargs["embed"].description)
        self.assertIsNone(message.edit.await_args.kwargs["view"])
        self.assertIsNone(message.edit.await_args.kwargs["content"])
        self.assertEqual(match.state, MatchState.VOTING)
        self.assertCountEqual(match.team_orange + match.team_blue, match.players)

    async def test_six_players_through_result_and_cleanup(self):
        match = await self.ready()
        profile = self.cog.store.get(1)
        profile.tracker_url = "https://rocketleague.tracker.network/rocket-league/profile/epic/Example/overview"
        profile.rl_name = "Example"
        self.members[0].display_name = "Updated name"
        await self.choose_balance()
        self.assertEqual(match.state, MatchState.VOTING)
        for m in self.members:
            m.move_to.assert_awaited_once()
        result = self.chat.send.await_args.kwargs["view"]
        self.assertIn("Series Winner", self.chat.send.await_args.kwargs["embed"].title)
        for member in self.members[:4]:
            last_click = self.click(member, self.chat)
            await result.orange_won.callback(last_click)
            result = last_click.response.edit_message.await_args.kwargs["view"]
        self.assertIsNone(result)
        locked = last_click.response.edit_message.await_args.kwargs["embed"]
        self.assertIn("Saving result", locked.title)
        self.assertIn(f"<#{match.lobby_channel_id}>", locked.description)
        self.assertEqual(match.state, MatchState.DONE)
        self.assertFalse(self.cog._timeout_tasks)
        self.assertFalse(self.cog.channels.all_active_matches())
        for ch in [self.lobby, self.orange, self.blue]:
            ch.delete.assert_awaited_once()
        self.queue.delete.assert_not_awaited()
        self.chat.delete.assert_awaited_once()
        self.assertTrue(any("embeds" in call.kwargs for call in self.queue.send.await_args_list))
        self.assertFalse(any("embeds" in call.kwargs for call in self.chat.send.await_args_list))
        saved = MatchHistoryStore(self.cog.match_history.path).get_result(match.match_id)
        self.assertEqual({r["user_id"] for r in saved["players"] if r["won"]},
                         {p.user_id for p in match.team_orange})
        self.assertEqual(saved["game_winners"], [])
        self.assertEqual((saved["orange_score"], saved["blue_score"]), (0, 0))
        self.assertEqual(saved["orange_team"], [p.user_id for p in match.team_orange])
        self.assertEqual(saved["blue_team"], [p.user_id for p in match.team_blue])
        self.assertTrue(saved["played_at"])
        self.assertTrue(all("post_mmr" in row for row in saved["players"]))
        self.assertEqual(saved["winner_side"], "orange")
        upload, announcement = self.queue.send.await_args_list[-2:]
        self.assertIn("embeds", announcement.kwargs)
        self.assertNotIn("view", announcement.kwargs)
        receipt = upload.kwargs
        self.assertNotIn("embeds", receipt)
        self.assertIn("Orange team", receipt["content"])
        self.assertEqual(receipt["view"].children[0].item.custom_id, f"series:replays:{match.match_id}")
        self.assertEqual({u.id for u in receipt["allowed_mentions"].users},
                         {p.user_id for p in match.team_orange})
        for player in match.players:
            self.assertEqual(f"<@{player.user_id}>" in receipt["content"], player in match.team_orange)
        exported = {p["discord_id"]: p for p in self.archive.oldest()["players"]}
        self.assertEqual(exported["1"]["discord_name"], "Updated name")
        self.assertEqual(exported["1"]["rl_name"], "Example")
        self.assertEqual(exported["2"]["rl_name"], "Test2")
        for row in saved["players"]:
            uid = row["user_id"]
            self.assertEqual(exported[str(uid)]["tracker_url"], self.cog.store.get(uid).tracker_url)
            self.assertEqual(exported[str(uid)]["rl_name"], self.cog.store.get(uid).rl_name)
        self.assertTrue(all(p["discord_name"] for p in exported.values()))
        self.assertEqual(self.archive.oldest()["match_id"], match.match_id)
        self.assertEqual(self.archive.oldest()["season"], self.cog.store.active_season_key)
        posted = next(c.kwargs["embeds"][0] for c in self.queue.send.await_args_list if "embeds" in c.kwargs)
        self.assertNotIn("0–0", posted.description)
        self.assertTrue(all(self.cog.store.get(m.id).career_games == 1 for m in self.members))

    async def test_failed_moves_leave_lobby_open_and_respect_other_calls(self):
        match = await self.ready()
        self.members[0].voice.channel = Mock(id=999)
        self.members[1].move_to.side_effect = discord.Forbidden(Mock(status=403, reason="no"), "move")
        self.members[2].voice = None
        await self.choose_balance()
        self.members[0].move_to.assert_not_awaited()
        self.members[1].move_to.assert_awaited_once()
        self.members[2].move_to.assert_not_awaited()
        self.lobby.delete.assert_not_awaited()
        self.assertIn("manually", self.chat.send.await_args.kwargs["content"])
        self.assertEqual(match.state, MatchState.VOTING)
        await self.cog._cancel_match(self.guild, match)
        self.lobby.delete.assert_awaited_once()
        self.assertFalse(self.cog.match_history.recent_results())

    async def test_decline_and_voice_deadline_record_observed_reliability_events(self):
        panel = QueuePanelView(self.cog, 10)
        for member in self.members:
            await panel.children[0].callback(self.click(member, self.queue))
        match, = self.cog.channels.all_active_matches()
        interaction = self.click(self.members[0], self.chat)
        await self.cog.handle_decline(interaction, match.match_id)
        summary = self.cog.queue_manager.reliability_summary(self.guild.id, self.members[0].id)
        self.assertEqual(summary["declined_match"], 1)

        panel = QueuePanelView(self.cog, 10)
        for member in self.members:
            await panel.children[0].callback(self.click(member, self.queue))
        match, = self.cog.channels.all_active_matches()
        match.voice_check_deadline_at = datetime.now(UTC) - timedelta(seconds=60)
        await self.cog._lobby_timeout(self.guild, match.match_id)
        totals = self.cog.queue_manager.reliability_event_counts(self.guild.id)
        self.assertEqual(totals["missed_lobby"], 6)

    async def test_manual_selection_and_disputed_result(self):
        match = await self.ready()
        vote = self.chat.send.await_args.kwargs["view"]
        for member in self.members[:4]:
            click = self.click(member, self.chat)
            await vote.vote_choose.callback(click)
        self.assertEqual(match.state, MatchState.CHOOSING)
        sides = click.response.edit_message.await_args.kwargs["view"]
        self.assertIsNone(click.response.edit_message.await_args.kwargs["content"])
        for index, member in enumerate(self.members):
            button = sides.orange if index < 3 else sides.blue
            await button.callback(self.click(member, self.chat))
        self.assertEqual(match.state, MatchState.VOTING)
        result = self.chat.send.await_args.kwargs["view"]
        await result.dispute.callback(self.click(self.members[0], self.chat))
        self.assertEqual(match.state, MatchState.DISPUTED)
        self.assertFalse(self.cog.match_history.recent_results())
        staff = self.click(self.members[0], self.chat)
        await self.cog.force_end.callback(self.cog, staff, Mock(value="blue"))
        confirm = staff.response.send_message.await_args.kwargs["view"]
        await confirm.confirm.callback(staff)
        self.assertEqual(match.state, MatchState.DONE)
        self.assertEqual(self.cog.store.get(6).career_wins, 1)
        self.assertEqual(self.cog.store.get(1).career_losses, 1)

    async def test_unavailable_embeds_fall_back_to_text_once(self):
        match = await self.ready()
        await self.choose_balance()
        result = self.chat.send.await_args.kwargs["view"]
        self.queue.send.reset_mock()
        error = discord.Forbidden(Mock(status=403, reason="denied"), "embeds")
        self.queue.send.side_effect = [None, error, None]
        with self.assertLogs(level="ERROR"):
            for m in self.members[:4]:
                last_click = self.click(m, self.chat)
                await result.blue_won.callback(last_click)
                result = last_click.response.edit_message.await_args.kwargs["view"]
        self.assertIn("/matchhistory", self.queue.send.await_args.kwargs["content"])
        prompt = self.queue.send.await_args_list[0].kwargs
        self.assertIn("Blue team", prompt["content"])
        self.assertEqual(prompt["view"].children[0].mid, match.match_id)
        self.assertIn(match.match_id, self.queue.send.await_args.kwargs["content"])
        self.assertEqual(len(self.cog.match_history.recent_results()), 1)
        self.assertEqual(self.queue.send.await_count, 3)
        self.assertFalse(self.cog.channels.all_active_matches())

    async def test_captains_draft_rejects_out_of_turn_and_completes(self):
        match = await self.ready()
        vote = self.chat.send.await_args.kwargs["view"]
        for member in self.members[:4]:
            click = self.click(member, self.chat)
            await vote.vote_captains.callback(click)
        draft = click.response.edit_message.await_args.kwargs["view"]
        self.assertIsNone(click.response.edit_message.await_args.kwargs["content"])
        orange = self.guild.get_member(match.captain_orange_id)
        blue = self.guild.get_member(match.captain_blue_id)
        await draft.children[0].callback(self.click(blue, self.chat))
        self.assertEqual(len(match.draft_pool), 4)
        for member in [orange, blue, orange, blue]:
            click = self.click(member, self.chat)
            await draft.children[0].callback(click)
            draft = click.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(match.state, MatchState.VOTING)
        self.assertEqual(len(match.team_orange), 3)
        self.assertEqual(len(match.team_blue), 3)
        self.assertCountEqual(match.team_orange + match.team_blue, match.players)
