import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.match import ActiveMatch, MatchState, TeamSide
from models.match_history import MatchHistoryStore
from models.player_store import PlayerStore
from models.queue import QueuedPlayer
from models.ranks import Rank
from views.match_views import WinnerVoteView


class Results(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = object.__new__(ScrimCog)
        self.cog.channels = ChannelQueueManager()
        self.cog.config = MagicMock(bot_channel_id=10)
        self.m = ActiveMatch("game", 10, [QueuedPlayer(i, str(i), Rank.A) for i in range(6)])
        self.m.state = MatchState.VOTING
        self.cog.channels.store_match(self.m)
        self.cog._finalize_match_winner = AsyncMock()
        self.cog.queue_manager = MagicMock()
        self.cog.queue_manager.record_moderation_action = MagicMock()
        self.cog.queue_manager.refresh_panel = AsyncMock(return_value=False)
        self.i = MagicMock()
        self.i.channel = MagicMock(spec=discord.TextChannel)
        self.i.response.edit_message = AsyncMock()
        self.i.response.send_message = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.i.guild.get_channel.return_value.send = AsyncMock()

    async def test_dispute(self):
        self.i.user.id = 7
        await self.cog.handle_dispute(self.i, "game")
        self.assertEqual(self.m.state, MatchState.VOTING)
        self.i.user.id = 1
        await self.cog.handle_dispute(self.i, "game")
        await self.cog.handle_winner_vote(self.i, "game", TeamSide.BLUE)
        self.assertEqual(self.m.state, MatchState.DISPUTED)
        self.assertTrue(self.cog.channels.user_in_active_match(1))
        self.assertFalse(self.m.winner_votes)
        self.cog._finalize_match_winner.assert_not_awaited()

    async def test_dispute_pings_configured_moderator_role_in_queue(self):
        self.i.user.id = 1
        lobby = MagicMock(spec=discord.TextChannel)
        lobby.id = 10
        lobby.send = AsyncMock()
        role = MagicMock()
        role.mention = "<@&1331304923081605252>"
        self.i.guild.get_channel.return_value = lobby
        self.i.guild.get_role.return_value = role
        await self.cog.handle_dispute(self.i, "game")
        self.assertIn("<@&1331304923081605252>", lobby.send.await_args.kwargs["content"])
        mentions = lobby.send.await_args.kwargs["allowed_mentions"]
        self.assertEqual(mentions.roles[0].id, 1331304923081605252)
        self.assertFalse(mentions.users)

    async def test_one_ballot_per_player_can_change_before_majority(self):
        for uid in (0, 1, 2, 2):
            self.i.user.id = uid
            await self.cog.handle_winner_vote(self.i, "game", TeamSide.BLUE)
        self.assertEqual(self.m.blue_vote_count(), 3)
        await self.cog.handle_winner_vote(self.i, "game", TeamSide.ORANGE)
        self.assertEqual(self.m.blue_vote_count(), 2)
        self.assertEqual(self.m.orange_vote_count(), 1)
        self.cog._finalize_match_winner.assert_not_awaited()

    async def test_duplicate_result(self):
        self.m.winner_votes = dict.fromkeys(range(3), TeamSide.BLUE)
        self.i.user.id = 3
        async def delay(**kwargs):
            await asyncio.sleep(0)
        self.i.response.edit_message.side_effect = delay
        await asyncio.gather(*(
            self.cog.handle_winner_vote(self.i, "game", TeamSide.BLUE) for _ in range(2)
        ))
        self.assertFalse(self.m.game_winners)
        self.cog._finalize_match_winner.assert_awaited_once_with(self.i.guild, self.m, TeamSide.BLUE)

    async def test_two_deciding_players_finalize_only_once(self):
        self.m.winner_votes = dict.fromkeys(range(3), TeamSide.ORANGE)
        other = MagicMock(user=MagicMock(id=4), channel=self.i.channel, guild=self.i.guild)
        other.response.send_message = AsyncMock()
        other.response.edit_message = AsyncMock()
        self.i.user.id = 3
        async def delay(**kwargs):
            await asyncio.sleep(0)
        self.i.response.edit_message.side_effect = delay
        await asyncio.gather(*(self.cog.handle_winner_vote(i, "game", TeamSide.ORANGE)
                               for i in (self.i, other)))
        self.assertFalse(self.m.game_winners)
        self.cog._finalize_match_winner.assert_awaited_once_with(self.i.guild, self.m, TeamSide.ORANGE)

    async def test_controls_and_threshold(self):
        self.assertTrue(WinnerVoteView(self.cog, "game").is_persistent())
        self.assertEqual(self.cog._votes_required(self.m), 4)
        self.m.players = self.m.players[:2]
        self.assertEqual(self.cog._votes_required(self.m), 2)

    def prepare_game(self):
        del self.cog._finalize_match_winner
        self.cog._timeout_tasks = {}
        self.cog.queue_manager = None
        self.cog.queue_manager = MagicMock()
        self.cog.queue_manager.record_moderation_action = MagicMock()
        self.cog.queue_manager.refresh_panel = AsyncMock(return_value=False)
        root = Path(self.enterContext(TemporaryDirectory()))
        self.cog.store = PlayerStore(root / "players.json")
        self.cog.match_history = MatchHistoryStore(root / "matches.json")
        self.i.guild.id = 100
        self.i.guild.get_channel.return_value = MagicMock(spec=discord.TextChannel)
        self.cog.update_player_discord_roles = AsyncMock(return_value=None)
        for p in self.m.players:
            self.cog.store.rank_check(p.user_id, 1800, Rank.A)
        self.m.team_orange = self.m.players[:3]
        self.m.team_blue = self.m.players[3:]

    async def test_role_failure_keeps_record_and_releases_players(self):
        self.prepare_game()
        error = discord.HTTPException(MagicMock(status=503, reason="Busy"), "roles")
        self.cog.update_player_discord_roles.side_effect = [error] + [None] * 5
        with self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertEqual(self.cog.update_player_discord_roles.await_count, 6)
        history = MatchHistoryStore(self.cog.match_history.path)
        players = PlayerStore(self.cog.store.path)
        records = history.get_result("game")["players"]
        self.assertEqual(len(records), 6)
        self.assertEqual({row["user_id"] for row in records if row["won"]}, {3, 4, 5})
        for row in records:
            profile = players.get(row["user_id"])
            self.assertEqual(profile.career_games, 1)
            self.assertEqual(profile.season_games, 1)
            self.assertEqual(profile.effective_mmr, 1810 if row["won"] else 1790)
            self.assertEqual(row["pre_profile"]["career_games"], 0)
        self.assertFalse(self.cog.channels.all_active_matches())

    async def test_history_uses_applied_loss_at_zero(self):
        self.prepare_game()
        self.cog.store.rank_check(1, 0, Rank.UNIVERSAL)
        self.m.players[1].rank = Rank.UNIVERSAL
        self.m.players[1].scrim_mmr = 0
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        rows = self.cog.match_history.get_result("game")["players"]
        self.assertEqual(next(r for r in rows if r["user_id"] == 1)["delta"], 7)
        self.assertEqual(self.cog.store.get(1).mmr_for_rank(Rank.UNIVERSAL), -7)

    async def test_existing_correct_tier_is_retained(self):
        member = self.i.guild.get_member.return_value
        correct, stale = MagicMock(id=10), MagicMock(id=20)
        member.roles = [correct, stale]
        member.remove_roles = AsyncMock()
        member.add_roles = AsyncMock()
        self.i.guild.get_role.return_value = correct
        self.cog.store = MagicMock()
        self.cog.rank_roles_store = MagicMock()
        self.cog.rank_roles_store.find_tier.return_value = {"role_id": 10, "rank_name": "A"}
        self.cog.rank_roles_store.all_tier_role_ids.return_value = {10, 20}
        await self.cog.update_player_discord_roles(self.i.guild, 1)
        self.assertEqual(member.remove_roles.await_args.args, (stale,))
        member.add_roles.assert_not_awaited()

    async def test_staff_target_is_scoped_and_unambiguous(self):
        self.m.text_channel_id = 20
        other = ActiveMatch("other", 10, [], text_channel_id=21)
        self.cog.channels.store_match(other)
        self.assertIsNone(self.cog._staff_target(10, None)[0])
        self.assertIs(self.cog._staff_target(10, "GAME")[0], self.m)
        self.assertIs(self.cog._staff_target(21, None)[0], other)
        self.assertIsNone(self.cog._staff_target(21, "game")[0])
        self.assertIsNone(self.cog._staff_target(999, "game")[0])

    async def test_force_end_does_not_retarget_during_defer(self):
        from unittest.mock import Mock
        self.i.channel_id = 10
        self.i.guild.owner_id = self.i.user.id = 7
        await self.cog.force_end.callback(self.cog, self.i, Mock(value="blue"))
        confirmation = self.i.response.send_message.await_args.kwargs["view"]
        self.cog.channels.clear_match("game")
        self.cog.channels.store_match(ActiveMatch("new", 10, [], state=MatchState.VOTING))
        await confirmation.confirm.callback(self.i)
        self.cog._finalize_match_winner.assert_not_awaited()
        self.assertIn("already ended", self.i.response.edit_message.await_args.kwargs["content"])

    async def test_force_end_confirmation_works_when_queue_is_not_global_bot_channel(self):
        self.i.channel_id = 10
        self.i.guild.owner_id = self.i.user.id = 7
        self.cog.config.bot_channel_id = 999
        await self.cog.force_end.callback(self.cog, self.i, MagicMock(value="blue"))
        confirmation = self.i.response.send_message.await_args.kwargs["view"]
        await confirmation.confirm.callback(self.i)
        self.cog._finalize_match_winner.assert_awaited_once_with(
            self.i.guild, self.m, TeamSide.BLUE, forced=True
        )

    async def test_queue_posts_replay_prompt_then_result_after_cleanup(self):
        from unittest.mock import patch
        self.prepare_game()
        lobby = MagicMock(spec=discord.TextChannel)
        lobby.id = self.m.lobby_channel_id

        async def check_finished(**kwargs):
            self.assertEqual(self.m.state, MatchState.DONE)
            self.assertIsNone(self.cog.channels.get_match(self.m.match_id))

        lobby.send = AsyncMock(side_effect=check_finished)
        self.i.guild.get_channel.return_value = lobby
        pre_mmr = {player.user_id: 1800 for player in self.m.players}
        with patch.object(self.cog, "_record_result", return_value=(
            pre_mmr, ["promotion notice"], ["demotion notice"], ["trial notice"], set()
        )):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertGreaterEqual(lobby.send.await_count, 3)
        self.assertIn("promotion notice", lobby.send.await_args_list[-3].kwargs["content"])
        self.assertIn("Series Complete", lobby.send.await_args.kwargs["embeds"][0].title)
        prompt = lobby.send.await_args_list[-2].kwargs
        self.assertIn("Blue team", prompt["content"])
        self.assertEqual(prompt["view"].children[0].mid, self.m.match_id)
        self.assertEqual({u.id for u in prompt["allowed_mentions"].users},
                         {p.user_id for p in self.m.team_blue})

    async def prepare_revert(self):
        self.prepare_game()
        self.i.user.id = self.i.guild.owner_id = 7
        self.i.response.defer = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.cog._apply_rank_role = AsyncMock()
        before = [self.cog.store.snapshot(i) for i in range(6)]
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        return before

    async def test_revert_rejects_foreign_guild_and_queued_players(self):
        await self.prepare_revert()
        self.i.guild.id = 101
        await self.cog.revertmatch.callback(self.cog, self.i, "game")
        self.assertIsNotNone(self.cog.match_history.get_result("game"))
        self.i.guild.id = 100
        self.cog.channels.join(55, self.m.players[2])
        await self.cog.revertmatch.callback(self.cog, self.i, "game")
        self.assertIsNotNone(self.cog.match_history.get_result("game"))
        self.assertEqual(self.cog.store.get(1).career_games, 1)

    async def test_revert_survives_role_error_and_repeat(self):
        before = await self.prepare_revert()
        async def failed_sync(member, rank):
            self.assertIsNone(self.cog.match_history.get_result("game"))
            self.assertEqual([self.cog.store.snapshot(i) for i in range(6)], before)
            raise discord.HTTPException(MagicMock(status=503, reason="busy"), "roles")
        self.cog._apply_rank_role.side_effect = failed_sync
        with self.assertLogs(level="ERROR"):
            await self.cog.revertmatch.callback(self.cog, self.i, " GAME ")
        await self.cog.revertmatch.callback(self.cog, self.i, "game")
        self.assertEqual(self.cog._apply_rank_role.await_count, 6)
        players = PlayerStore(self.cog.store.path)
        self.assertEqual([players.snapshot(i) for i in range(6)], before)
        self.assertIsNone(MatchHistoryStore(self.cog.match_history.path).get_result("game"))

    async def test_legacy_revert_uses_saved_mmr_before_floor(self):
        await self.prepare_revert()
        entry = self.cog.match_history.get_result("game")["players"][-1]
        entry.pop("pre_profile")
        entry["pre_mmr"] = 2
        self.cog.store.set_mmr(entry["user_id"], 0)
        await self.cog.revertmatch.callback(self.cog, self.i, "game")
        restored = PlayerStore(self.cog.store.path).get(entry["user_id"])
        self.assertEqual(restored.effective_mmr, 2)
        self.assertEqual(restored.career_games, 0)

    async def test_interrupted_player_save_can_retry_once(self):
        from unittest.mock import patch
        self.prepare_game()
        store = self.cog.store
        before = [store.snapshot(i) for i in range(6)]
        real_save = store._save
        calls = 0

        def interrupt():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OSError("interrupted")
            real_save()

        with patch.object(store, "_save", side_effect=interrupt), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertEqual(self.m.state, MatchState.DISPUTED)
        recovered = PlayerStore(store.path)
        self.assertEqual([recovered.snapshot(i) for i in range(6)], before)
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE, forced=True)
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE, forced=True)
        self.assertTrue(all(store.get(i).career_games == 1 for i in range(6)))
        self.assertEqual(len(self.cog.match_history.recent_results()), 1)

    async def test_interrupted_history_save_restores_both_stores(self):
        from unittest.mock import patch
        self.prepare_game()
        history = self.cog.match_history
        original = history._save
        def interrupt_once():
            original()
            if history.get_result("game"):
                raise OSError("busy")
        with patch.object(history, "_save", side_effect=interrupt_once), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertIsNone(history.get_result("game"))
        self.assertIsNone(MatchHistoryStore(history.path).get_result("game"))
        self.assertTrue(all(self.cog.store.get(i).career_games == 0 for i in range(6)))
        self.assertEqual(self.m.state, MatchState.DISPUTED)

    async def test_persistent_storage_failure_blocks_repeat_awards(self):
        from unittest.mock import patch
        self.prepare_game()
        with patch.object(self.cog.store, "_save", side_effect=OSError("full")), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE, forced=True)
        self.assertEqual(self.m.state, MatchState.SAVE_FAILED)
        self.assertTrue(self.cog.channels.user_in_active_match(0))
        self.assertFalse(self.cog.match_history.recent_results())

    async def test_duplicates_on_roster_do_not_award_points(self):
        self.prepare_game()
        self.m.team_blue[1] = self.m.team_orange[0]
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertEqual(self.m.state, MatchState.DISPUTED)
        self.assertTrue(all(self.cog.store.get(i).career_games == 0 for i in range(6)))

    async def test_revert_restores_streak_and_season_after_promotion(self):
        self.prepare_game()
        self.i.user.id = self.i.guild.owner_id = 7
        self.i.response.defer = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.cog._apply_rank_role = AsyncMock()
        self.cog.store.rank_check(4, 1449, Rank.C)
        self.m.players[4].rank = Rank.C
        self.m.players[4].scrim_mmr = 1449
        before = self.cog.store.snapshot(4)
        await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        promoted = PlayerStore(self.cog.store.path).get(4)
        self.assertEqual(promoted.rank, Rank.B)
        self.assertEqual(promoted.season_mmr_delta, 101)
        self.assertEqual(promoted.best_win_streak, 1)
        await self.cog.revertmatch.callback(self.cog, self.i, "game")
        self.assertEqual(PlayerStore(self.cog.store.path).snapshot(4), before)

    async def test_journal_error_prevents_first_award(self):
        from unittest.mock import patch
        self.prepare_game()
        with patch("models.match_history.write_json_atomic", side_effect=OSError("full")), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertTrue(all(self.cog.store.get(i).career_games == 0 for i in range(6)))
        self.assertFalse(self.cog.match_history.pending_results())
        self.assertEqual(self.m.state, MatchState.DISPUTED)

    async def test_failed_release_does_not_undo_completed_game(self):
        from unittest.mock import patch
        self.prepare_game()
        with patch.object(self.cog.match_history, "release_result", side_effect=OSError("busy")), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        reopened = MatchHistoryStore(self.cog.match_history.path)
        self.assertEqual(reopened.pending_results()[0].match_id, "game")
        self.assertIsNotNone(reopened.get_result("game"))
        self.assertEqual(self.m.state, MatchState.SAVE_FAILED)
        self.assertTrue(all(self.cog.store.get(i).career_games == 1 for i in range(6)))
