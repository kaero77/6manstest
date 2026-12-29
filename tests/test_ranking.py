import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cogs.scrim import ScrimCog
from models.achievements import unlocked_achievements
from models.guild_store import GuildStore
from models.match_history import MatchHistoryStore, MatchResult
from models.mmr import calculate_mmr_delta, team_average_mmr
from models.player_store import PlayerProfile, PlayerStore
from models.promotion import check_promotion_status, leaderboard_position
from models.ranks import (
    Rank,
    auto_demote_threshold,
    auto_promo_threshold,
    mmr_to_rank,
)


class RankCalculationTests(unittest.TestCase):
    def test_rank_boundaries(self):
        boundaries = (
            (0, Rank.D),
            (-1, Rank.D),
            (1099, Rank.D),
            (1100, Rank.D),
            (1299, Rank.D),
            (1300, Rank.C),
            (1549, Rank.C),
            (1550, Rank.B),
            (1749, Rank.B),
            (1750, Rank.A),
            (1849, Rank.A),
            (1850, Rank.X),
            (1999, Rank.X),
            (2000, Rank.S),
        )
        for mmr, expected in boundaries:
            with self.subTest(mmr=mmr):
                self.assertEqual(mmr_to_rank(mmr), expected)

    def test_mmr_change_caps_and_team_strength(self):
        self.assertEqual(calculate_mmr_delta(True, 1000, 1200), 13)
        self.assertEqual(calculate_mmr_delta(True, 1200, 1000), 7)
        self.assertEqual(calculate_mmr_delta(False, 1000, 1200), 7)
        self.assertEqual(calculate_mmr_delta(False, 1200, 1000), 13)
        self.assertEqual(calculate_mmr_delta(True, 1000, 1000), 10)

    def test_team_strength_mmr_delta_is_symmetric_away_from_zero_floor(self):
        for difference in range(-200, 201):
            with self.subTest(difference=difference):
                winner_delta = calculate_mmr_delta(True, 1000, 1000 + difference)
                loser_delta = calculate_mmr_delta(False, 1000 + difference, 1000)
                self.assertEqual(winner_delta, loser_delta)

    def test_repeated_match_rating_changes_are_zero_sum_above_floor(self):
        team_a = [100000, 100000, 100000]
        team_b = [120000, 120000, 120000]
        initial_total = sum(team_a) + sum(team_b)
        for _ in range(100):
            average_a = sum(team_a) / len(team_a)
            average_b = sum(team_b) / len(team_b)
            delta = calculate_mmr_delta(True, average_a, average_b)
            team_a = [mmr + delta for mmr in team_a]
            team_b = [max(0, mmr - calculate_mmr_delta(False, average_b, average_a)) for mmr in team_b]
        self.assertEqual(sum(team_a) + sum(team_b), initial_total)

    def test_team_average_handles_empty_and_multiple_players(self):
        self.assertEqual(team_average_mmr([], {}), 0.0)
        self.assertEqual(team_average_mmr([1, 2, 3], {1: 900, 2: 1000, 3: 1100}), 1000)

    def test_existing_promotion_thresholds(self):
        self.assertEqual(auto_promo_threshold(Rank.D), 1250)
        self.assertEqual(auto_demote_threshold(Rank.D), 950)


class PlayerProgressionTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "players.json"
        self.store = PlayerStore(self.path)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_lower_tier_queue_updates_only_that_tiers_mmr_and_ladder(self):
        self.store.rank_check(900, 1760, Rank.A)
        start_a = self.store.get(900).mmr_for_rank(Rank.A)
        self.assertEqual(self.store.get(900).mmr_for_rank(Rank.B), 1550)
        self.store.record_game(900, True, mmr_delta=10, queue_rank=Rank.B)
        profile = self.store.get(900)
        self.assertEqual(profile.mmr_for_rank(Rank.A), start_a)
        self.assertEqual(profile.mmr_for_rank(Rank.B), 1560)
        self.assertEqual(self.store.players_with_rank(Rank.B)[0].effective_mmr, 1560)
        snapshot = self.store.snapshot(900)
        self.store.record_game(900, False, mmr_delta=20, queue_rank=Rank.B)
        self.store.restore_snapshot(900, snapshot)
        self.assertEqual(self.store.get(900).mmr_for_rank(Rank.B), 1560)
        self.assertEqual(self.store.get(900).mmr_for_rank(Rank.A), start_a)

    def test_universal_queue_mmr_is_separate_and_can_go_negative(self):
        self.store.rank_check(901, 1760, Rank.A)
        profile = self.store.get(901)
        self.assertEqual(profile.mmr_for_rank(Rank.UNIVERSAL), 0)
        self.store.record_game(901, False, mmr_delta=13, queue_rank=Rank.UNIVERSAL)
        self.assertEqual(profile.mmr_for_rank(Rank.UNIVERSAL), -13)
        self.assertEqual(profile.mmr_for_rank(Rank.A), 1760)
        self.assertEqual(self.store.players_with_rank(Rank.UNIVERSAL)[0].effective_mmr, -13)

    def test_legacy_e_profiles_keep_earned_mmr_in_d(self):
        self.path.write_text(json.dumps({"_meta": {"active_season_key": "Season-2"}, "902": {
            "rank": "E", "scrim_mmr": 1080, "checked_mmr": 1080, "peak_mmr": 1090,
            "season_peak_mmr": 1085, "season_mmr_delta": 80,
            "mmr_by_rank": {"E": 1080}, "games_played": 5, "wins": 2, "losses": 3,
        }}), encoding="utf-8")
        profile = PlayerStore(self.path).get(902)
        self.assertEqual(profile.rank, Rank.D)
        self.assertEqual(PlayerStore(self.path).get(902).effective_mmr, 1080)
        self.assertEqual(profile.mmr_for_rank(Rank.UNIVERSAL), 0)
        self.assertEqual(profile.retired_rank_mmr["E"], 1080)
        self.assertEqual(profile.retired_rank_mmr["E_peak_mmr"], 1090)
        self.assertEqual(profile.peak_mmr, 1090)
        self.assertEqual(profile.season_peak_mmr, 1085)
        self.assertEqual(profile.season_mmr_delta, 80)
        self.assertEqual((profile.games_played, profile.wins, profile.losses), (5, 2, 3))

    def test_any_rank_can_join_universal_with_independent_rating(self):
        self.store.rank_check(903, 1760, Rank.A)
        cog = object.__new__(ScrimCog)
        cog.store = self.store
        player = cog._make_queued_player(SimpleNamespace(id=903, display_name="A player"), Rank.UNIVERSAL)
        self.assertEqual(player.rank, Rank.UNIVERSAL)
        self.assertEqual(player.mmr, 0)
        self.assertEqual(self.store.get(903).mmr_for_rank(Rank.A), 1760)
        unranked = cog._make_queued_player(SimpleNamespace(id=904, display_name="New player"), Rank.UNIVERSAL)
        self.assertIsNotNone(unranked)
        self.assertEqual(unranked.mmr, 0)

    def test_legacy_e_role_mapping_migrates_to_d(self):
        path = Path(self.tempdir.name) / "guilds.json"
        path.write_text(json.dumps({"1": {"rank_roles": {"E": 99}, "channel_rank_links": {"10": 99}}}),
                        encoding="utf-8")
        guild_store = GuildStore(path)
        self.assertEqual(guild_store.get_rank_role(1, Rank.D), 99)
        self.assertNotIn("E", guild_store.all_rank_roles(1))
        self.assertEqual(guild_store.get_channel_rank_link(1, 10), 99)

    def test_existing_d_role_takes_precedence_over_e(self):
        cfg = GuildStore._parse_config({"rank_roles": {"E": 99, "D": 88, "UNIVERSAL": 77},
                                        "channel_rank_links": {"10": 99, "11": 77}})
        self.assertEqual(cfg.rank_roles, {"D": 88, "UNIVERSAL": 77})
        self.assertEqual(cfg.channel_rank_links, {10: 88, 11: 77})

    def test_record_game_tracks_peak_career_and_season(self):
        self.store.rank_check(1, 1200, Rank.D)
        profile = self.store.record_game(1, True, mmr_delta=13)
        self.assertEqual(profile.effective_mmr, 1213)
        self.assertEqual(profile.peak_mmr, 1213)
        self.assertEqual((profile.career_games, profile.career_wins, profile.career_losses), (1, 1, 0))
        self.assertEqual((profile.season_games, profile.season_wins, profile.season_losses), (1, 1, 0))

    def test_season_high_survives_losses_reload_revert_and_quarter_change(self):
        self.store.rank_check(5, 1250, Rank.D)
        self.store.record_game(5, True, mmr_delta=10)
        self.store.record_game(5, False, mmr_delta=13)
        store = PlayerStore(self.path)
        self.assertEqual(store.get(5).season_peak_mmr, 1260)
        before = store.snapshot(5)
        store.adjust_mmr(5, 100)
        self.assertEqual(store.get(5).season_peak_mmr, 1347)
        store.restore_snapshot(5, before)
        self.assertEqual(store.get(5).season_peak_mmr, 1260)
        store.get(5).season_key = "2020-Q1"
        profile = store.record_game(5, False, mmr_delta=10)
        self.assertEqual(profile.season_peak_mmr, 1247)
        self.assertEqual(profile.peak_mmr, 1260)

    def test_calendar_quarter_change_does_not_reset_active_season(self):
        self.store.rank_check(51, 1500, Rank.C)
        original_key = self.store.active_season_key
        self.store.record_game(51, True, mmr_delta=10)
        with patch("models.player_store.current_season_key", return_value="2027-Q1"):
            self.store.record_game(51, False, mmr_delta=10)
        profile = PlayerStore(self.path).get(51)
        self.assertEqual(profile.season_key, self.store.active_season_key)
        self.assertEqual((profile.season_games, profile.season_wins, profile.season_losses), (2, 1, 1))
        self.assertNotIn(original_key, profile.season_history)

    def test_manual_season_reset_archives_and_survives_reload(self):
        self.store.rank_check(52, 1500, Rank.C)
        original_key = self.store.active_season_key
        self.store.record_game(52, True, mmr_delta=10)
        self.assertEqual(self.store.start_new_season("Season-2"), 1)
        profile = PlayerStore(self.path).get(52)
        self.assertEqual(profile.season_key, "Season-2")
        self.assertEqual((profile.season_games, profile.season_wins, profile.season_losses), (0, 0, 0))
        self.assertEqual(profile.season_history[original_key]["wins"], 1)
        self.assertEqual(PlayerStore(self.path).active_season_key, "Season-2")
        self.store.record_game(52, False, mmr_delta=10)
        profile = PlayerStore(self.path).get(52)
        self.assertEqual((profile.season_games, profile.season_losses), (1, 1))
        self.assertEqual((profile.career_games, profile.career_wins, profile.career_losses), (2, 1, 1))

    def test_manual_season_reset_rejects_reused_or_invalid_key(self):
        with self.assertRaises(ValueError):
            self.store.start_new_season(self.store.active_season_key)
        with self.assertRaises(ValueError):
            self.store.start_new_season("not a valid season")

    def test_peak_persists_and_legacy_profiles_migrate(self):
        self.path.write_text(json.dumps({"5": {"rank": "C", "scrim_mmr": 1450, "games_played": 9, "wins": 5, "losses": 4}}), encoding="utf-8")
        migrated = PlayerStore(self.path).get(5)
        self.assertEqual(migrated.peak_mmr, 1450)
        self.assertEqual(migrated.career_games, 9)
        self.assertEqual(migrated.career_wins, 5)
        PlayerStore(self.path).set_mmr(5, 1300)
        reloaded = PlayerStore(self.path).get(5)
        self.assertEqual(reloaded.peak_mmr, 1450)

    def test_auto_promotion_and_demotion_keep_mmr_rules(self):
        self.store.rank_check(10, 1450, Rank.C)
        self.assertEqual(self.store.try_auto_promote(10), Rank.B)
        self.assertEqual(self.store.get(10).effective_mmr, 1550)
        self.store.set_mmr(10, 1150)
        self.assertEqual(self.store.try_auto_demote(10), Rank.C)
        self.assertEqual(self.store.get(10).effective_mmr, 1450)
        self.assertEqual(self.store.get(10).mmr_for_rank(Rank.B), 1150)

    def test_rlcs_classification_does_not_change_mmr_ladder(self):
        self.store.set_rank(12, Rank.D)
        self.assertEqual(self.store.get(12).effective_mmr, 1100)
        self.store.set_rank(12, Rank.S)
        self.assertEqual(self.store.get(12).rank, Rank.S)
        self.assertEqual(self.store.get(12).effective_mmr, 1100)
        self.store.set_mmr(12, 1550)
        self.assertEqual(self.store.get(12).rank, Rank.S)
        self.assertEqual(self.store.get(12).effective_mmr, 1550)

    def test_rank_positions_and_trial_eligibility(self):
        self.store.set_rank(1, Rank.D)
        self.store.set_rank(2, Rank.D)
        self.store.set_mmr(1, 1300)
        self.store.set_mmr(2, 1250)
        self.store.get(1).games_played = 7
        self.assertEqual(leaderboard_position(self.store, self.store.get(1)), 1)
        self.assertTrue(self.store.can_earn_trial(1, 1))
        self.assertTrue(check_promotion_status(self.store, self.store.get(1)).reason)

    def test_trial_votes_reject_self_duplicate_and_other_rank(self):
        self.store.set_rank(1, Rank.D)
        self.store.set_rank(2, Rank.D)
        self.store.set_rank(3, Rank.C)
        self.store.set_rank(4, Rank.D)
        self.store.set_rank(6, Rank.D)
        self.assertEqual(self.store.grant_trial(1), Rank.C)
        self.assertFalse(self.store.cast_trial_vote(1, 1)[0])
        self.assertFalse(self.store.cast_trial_vote(1, 3)[0])
        self.assertEqual(self.store.cast_trial_vote(1, 2), (True, "Vote recorded (1/3)."))
        self.assertFalse(self.store.cast_trial_vote(1, 2)[0])
        self.assertEqual(self.store.cast_trial_vote(1, 4), (True, "Vote recorded (2/3)."))
        self.assertEqual(self.store.cast_trial_vote(1, 5), (False, "Only players in the same rank can vote on this trial."))
        self.assertEqual(self.store.cast_trial_vote(1, 6), (True, "Promotion trial passed."))
        self.assertEqual(self.store.get(1).rank, Rank.C)

    def test_snapshot_restore_is_exact(self):
        self.store.rank_check(7, 1350, Rank.D)
        self.store.record_game(7, False, mmr_delta=11)
        before = self.store.snapshot(7)
        self.store.record_game(7, True, mmr_delta=13)
        self.store.try_auto_promote(7)
        self.store.restore_snapshot(7, before)
        self.assertEqual(self.store.snapshot(7), before)

    def test_trial_and_votes_survive_restart(self):
        self.store.set_rank(20, Rank.D)
        self.store.set_rank(21, Rank.D)
        self.store.grant_trial(20)
        self.store.cast_trial_vote(20, 21)
        restored = PlayerStore(self.path).get(20)
        self.assertEqual(restored.trial_rank, Rank.C)
        self.assertEqual(restored.trial_votes, {21})

    def test_achievements_are_derived_from_profile_stats(self):
        profile = PlayerProfile(user_id=22, rank=Rank.A, career_games=100, career_wins=50, current_streak=5, best_win_streak=5, peak_mmr=1800)
        names = {achievement.name for achievement in unlocked_achievements(profile)}
        self.assertEqual(names, {"First Win", "Double Digits", "Veteran Winner", "Centurion", "On a Roll", "Grand Champion"})

    def test_pair_achievements_need_recorded_eligible_pair_stats(self):
        profile = PlayerProfile(user_id=23)
        pair_stats = {
            "teammates": [{"games": 5, "wins": 4, "win_rate": 80.0}],
            "opponents": [{"games": 4, "wins": 4, "win_rate": 100.0}],
        }
        names = {row.name for row in unlocked_achievements(profile, pair_stats)}
        self.assertIn("Duo Chemistry", names)
        self.assertNotIn("Rivalry Winner", names)
        self.assertNotIn("Duo Chemistry", {row.name for row in unlocked_achievements(profile)})

    def test_best_streak_and_achievement_survive_loss_and_restart(self):
        self.store.set_rank(23, Rank.D)
        for _ in range(5):
            self.store.record_game(23, True, mmr_delta=0)
        profile = self.store.record_game(23, False, mmr_delta=0)
        self.assertEqual(profile.current_streak, -1)
        self.assertEqual(profile.best_win_streak, 5)
        self.assertIn("On a Roll", {a.name for a in unlocked_achievements(profile)})
        restarted = PlayerStore(self.path).get(23)
        self.assertEqual(restarted.best_win_streak, 5)

    def test_promotion_floor_adjustment_counts_in_season_mmr(self):
        self.store.rank_check(24, 1450, Rank.C)
        self.assertEqual(self.store.try_auto_promote(24), Rank.B)
        self.assertEqual(self.store.get(24).season_mmr_delta, 100)

    def test_staff_promotion_floor_adjustment_counts_in_season_mmr(self):
        self.store.rank_check(25, 1250, Rank.D)
        self.store.promote(25, Rank.C)
        self.assertEqual(self.store.get(25).season_mmr_delta, 50)

    def test_player_match_history_filters_and_persists_removal(self):
        history_path = Path(self.tempdir.name) / "matches.json"
        history = MatchHistoryStore(history_path)
        history.add_result(MatchResult("m1", 1, 2, "ORANGE", 3, 1, [{"user_id": 30, "won": True, "delta": 10}]))
        history.add_result(MatchResult("m2", 1, 2, "BLUE", 0, 3, [{"user_id": 31, "won": True, "delta": 10}]))
        self.assertEqual([r["match_id"] for r in history.player_results(30)], ["m1"])
        self.assertFalse(history.has_later_player_results("m1"))
        history.add_result(MatchResult("m3", 1, 2, "BLUE", 0, 3, [{"user_id": 30, "won": False, "delta": 10}]))
        self.assertTrue(history.has_later_player_results("m1"))
        self.assertEqual(history.recent_results(0), [])
        history.remove_result("m1")
        self.assertIsNone(MatchHistoryStore(history_path).get_result("m1"))


if __name__ == "__main__":
    unittest.main()

