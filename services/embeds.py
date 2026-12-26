from datetime import UTC, timedelta

import discord

from models.match import SERIES_WINS_TO_TAKE, ActiveMatch, TeamSide
from models.player_store import PlayerProfile, PlayerStore
from models.promotion import PromotionStatus
from models.seasons import season_values
from services.scrim_channels import format_team_list

FOOTER_TEXT = "Made by kayvee | SSA 6 Mans"
COLOR_BLURPLE = 0x5865F2
COLOR_CHARCOAL = 0x2B2D31
COLOR_CRIMSON = 0xED4245
COLOR_ORANGE = 0xF39C12
RANK_COLORS = {
    "E": 0x5865F2,
    "D": 0x3498DB,
    "C": 0x57F287,
    "B": 0xFEE75C,
    "A": 0xED4245,
    "S": 0xEB459E,
    "X": 0x9B59B6,
}


def _winrate(profile: PlayerProfile) -> float:
    if profile.games_played <= 0:
        return 0.0
    return profile.wins / profile.games_played * 100


def _streak_text(profile: PlayerProfile) -> str:
    if profile.current_streak > 0:
        return f"W{profile.current_streak}"
    if profile.current_streak < 0:
        return f"L{abs(profile.current_streak)}"
    return "—"


def _apply_footer(embed: discord.Embed) -> None:
    embed.set_footer(text=FOOTER_TEXT)


def lobby_ready_embed(match: ActiveMatch) -> discord.Embed:
    ready = set(match.ready_players)
    rows = []
    for player in match.players:
        marker = "🟢 IN VOICE" if player.user_id in ready else "🔴 MISSING"
        rows.append(f"{marker} <@{player.user_id}> — Rank {player.rank.value} — {player.mmr} MMR")

    custom = ""
    if match.private_match_name and match.private_match_password:
        custom = (
            f"\n\n**Private Match Info**\n"
            f"Name: `{match.private_match_name}`\n"
            f"Password: `{match.private_match_password}`"
        )

    if match.all_ready:
        voice_status = "\n\n✅ Everyone is in lobby voice. Team selection is starting."
    else:
        voice_status = (
            "\n\n⏱️ If anyone is still missing, this lobby closes "
            + _lobby_deadline_text(match)
            + "\nJoin lobby voice to confirm. Team selection starts when everyone is in voice."
        )

    embed = discord.Embed(
        title=f"🎮 Lobby {match.channel_prefix.replace('-', ' ').title()} #{match.match_number}",
        description=(
            f"⏱️ Voice check: **{len(ready)}/{len(match.players)}** players ready\n\n"
            + "\n".join(rows)
            + voice_status
            + custom
        ),
        color=COLOR_BLURPLE,
    )
    if match.text_channel_id:
        embed.add_field(name="💬 Scrim Chat", value=f"<#{match.text_channel_id}>", inline=True)
    if match.lobby_voice_id:
        embed.add_field(name="🔊 Lobby Voice", value=f"<#{match.lobby_voice_id}>", inline=True)
    _apply_footer(embed)
    return embed


def _lobby_deadline_text(match: ActiveMatch) -> str:
    deadline = match.voice_check_deadline_at
    if deadline is None:
        deadline = match.created_at + timedelta(minutes=5)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return f"<t:{int(deadline.timestamp())}:R>."


def team_vote_embed(match: ActiveMatch, *, deadline: int | None = None, outcome: str | None = None) -> discord.Embed:
    counts = match.team_vote_counts()
    total = len(match.players)
    voted_ids = set(match.team_votes.keys())
    remaining = total - len(voted_ids)

    balance_voters = [uid for uid, v in match.team_votes.items() if v == "balance"]
    captains_voters = [uid for uid, v in match.team_votes.items() if v == "captains"]
    randomize_voters = [uid for uid, v in match.team_votes.items() if v == "randomize"]

    def _voter_list(uids: list[int]) -> str:
        return " ".join(f"<@{uid}>" for uid in uids) if uids else "None"

    player_list = "\n".join(
        f"`{i + 1:02}` <@{p.user_id}> — Rank {p.rank.value} — {p.mmr} MMR"
        for i, p in enumerate(match.players)
    )

    status = "**Vote for how to split teams.** Majority wins."
    if outcome:
        status = f"**Voting closed** · {outcome}"
    elif deadline is not None:
        status += f"\n⏳ Voting ends <t:{deadline}:R>. Without a majority, teams are randomized."
    embed = discord.Embed(
        title="🗳️ Team Selection Vote",
        description=(
            f"Match `{match.match_id}`\n\n"
            f"{player_list}\n\n"
            f"{status}"
        ),
        color=COLOR_CHARCOAL,
    )
    embed.add_field(
        name=f"⚖️ Balance Teams ({counts['balance']})",
        value=_voter_list(balance_voters),
        inline=False,
    )
    embed.add_field(
        name=f"👑 Captains Draft ({counts['captains']})",
        value=_voter_list(captains_voters),
        inline=False,
    )
    embed.add_field(
        name=f"🎲 Randomize ({counts['randomize']})",
        value=_voter_list(randomize_voters),
        inline=False,
    )
    embed.add_field(name=f"Choose sides ({counts['choose']})",
                    value=_voter_list([u for u, v in match.team_votes.items() if v == "choose"]), inline=False)
    if any(p.party_id is not None for p in match.players):
        embed.remove_field(3)
        embed.remove_field(1)
        embed.description += "\nParties stay together. Only balanced and random splits are available."
    tally = f"**{len(voted_ids)}/{total}** voted"
    if not outcome:
        tally += f" — **{remaining}** remaining"
    embed.add_field(name="📊 Voting", value=tally, inline=False)
    _apply_footer(embed)
    return embed


def draft_embed(match) -> discord.Embed:
    pool = "\n".join(f"<@{p.user_id}> — {p.mmr} MMR" for p in match.draft_pool) or "No players left."
    turn = match.draft_turn.value.title() if match.draft_turn else "Done"
    captain = match.captain_orange_id if match.draft_turn == TeamSide.ORANGE else match.captain_blue_id
    side_emoji = "🟧" if match.draft_turn == TeamSide.ORANGE else "🟦"
    embed = discord.Embed(
        title="👑 Captains Draft",
        description=f"Current pick: {side_emoji} <@{captain}> for **{turn}**",
        color=COLOR_CHARCOAL,
    )
    embed.add_field(name="🟧 Orange", value=format_team_list(match.team_orange, "Orange") or "Empty", inline=True)
    embed.add_field(name="🟦 Blue", value=format_team_list(match.team_blue, "Blue") or "Empty", inline=True)
    embed.add_field(name="📋 Available", value=pool, inline=False)
    _apply_footer(embed)
    return embed


def match_ready_embed(match) -> discord.Embed:
    embed = discord.Embed(
        title="✅ Match Started",
        description=(
            f"Match ID: `{match.match_id}`\n"
            f"💬 Scrim chat: <#{match.text_channel_id}>\n"
            f"🔊 Team voice: <#{match.voice_orange_id}> and <#{match.voice_blue_id}>"
        ),
        color=COLOR_BLURPLE,
    )
    embed.add_field(name="🟧 Orange", value=format_team_list(match.team_orange, "Orange") or "Empty", inline=True)
    embed.add_field(name="🟦 Blue", value=format_team_list(match.team_blue, "Blue") or "Empty", inline=True)
    _apply_footer(embed)
    return embed


def winner_vote_embed(match, votes_required: int) -> discord.Embed:
    orange_voters = [uid for uid, v in match.winner_votes.items() if v == TeamSide.ORANGE]
    blue_voters = [uid for uid, v in match.winner_votes.items() if v == TeamSide.BLUE]
    orange_voters_text = " ".join(f"<@{uid}>" for uid in orange_voters) or "None"
    blue_voters_text = " ".join(f"<@{uid}>" for uid in blue_voters) or "None"

    embed = discord.Embed(
        title=f"🏆 Series Game {len(match.game_winners) + 1} Vote",
        description=(
            f"Match ID: `{match.match_id}`\n"
            f"Best of 5 · Series score: 🟧 **{match.orange_score}** – **{match.blue_score}** 🟦\n"
            f"Votes needed: **{votes_required}**\n"
            f"First team to **{SERIES_WINS_TO_TAKE}** game wins takes the series. MMR is applied once after the series."
        ),
        color=COLOR_CHARCOAL,
    )
    embed.add_field(name=f"🟧 Orange ({match.orange_vote_count()})", value=orange_voters_text, inline=True)
    embed.add_field(name=f"🟦 Blue ({match.blue_vote_count()})", value=blue_voters_text, inline=True)
    embed.add_field(name="🟧 Orange Team", value=format_team_list(match.team_orange, "Orange") or "Empty", inline=False)
    embed.add_field(name="🟦 Blue Team", value=format_team_list(match.team_blue, "Blue") or "Empty", inline=False)
    _apply_footer(embed)
    return embed


def rank_card_embed(
    user: discord.User | discord.Member,
    profile: PlayerProfile,
    position: int | None,
    status: PromotionStatus,
) -> discord.Embed:
    embed = discord.Embed(
        title=f"{user.display_name} · Rank {profile.rank.value}",
        description=status.reason or "Competitive player profile",
        color=RANK_COLORS.get(profile.rank.value, COLOR_BLURPLE),
    )
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="📈 MMR", value=f"**{profile.effective_mmr}**", inline=True)
    embed.add_field(name="🏔️ Peak MMR", value=f"**{profile.peak_mmr}**", inline=True)
    embed.add_field(name="🏆 Leaderboard", value=f"**#{position}**" if position else "Unranked", inline=True)
    embed.add_field(name="🔥 Streak", value=f"**{_streak_text(profile)}**", inline=True)
    embed.add_field(name="🏅 Best Win Streak", value=f"**{profile.best_win_streak}**", inline=True)
    embed.add_field(name="📊 Record", value=f"**{profile.wins}W — {profile.losses}L**", inline=True)
    embed.add_field(name="📈 Win Rate", value=f"**{_winrate(profile):.1f}%**", inline=True)
    embed.add_field(name="🎮 Games", value=f"**{profile.games_played}**", inline=True)
    checked = f"{profile.checked_mmr} MMR" if profile.rank_checked else "Manual / unset"
    embed.add_field(name="📋 Rank Check", value=checked, inline=True)
    embed.add_field(name="📊 Net Games", value=f"**{profile.net_games:+d}**", inline=True)
    games, wins, losses, delta = season_values(profile)
    embed.add_field(name="📅 Season", value=f"**{wins}W–{losses}L** · {delta:+d} MMR · {games} games", inline=False)
    embed.add_field(
        name="📚 Career",
        value=f"**{profile.career_wins}W–{profile.career_losses}L** · {profile.career_games} games",
        inline=False,
    )
    _apply_footer(embed)
    return embed


def build_match_results_embeds(
    guild: discord.Guild,
    match: ActiveMatch,
    winner: TeamSide,
    store: PlayerStore,
    pre_mmr: dict[int, int],
) -> list[discord.Embed]:
    winners = match.team_orange if winner == TeamSide.ORANGE else match.team_blue
    losers = match.team_blue if winner == TeamSide.ORANGE else match.team_orange
    loser_label = "Blue" if winner == TeamSide.ORANGE else "Orange"
    winner_emoji = "🟧" if winner == TeamSide.ORANGE else "🟦"

    def rows(players, label: str) -> str:
        lines = []
        for player in players:
            profile = store.get(player.user_id)
            before = pre_mmr[player.user_id]
            after = profile.effective_mmr
            delta = after - before
            direction = f"+{delta}" if delta >= 0 else str(delta)
            rank = profile.rank.value if profile.rank else "?"
            lines.append(
                f"<@{player.user_id}>  ·  Rank {rank}  ·  **{after} MMR** ({direction})  ·  "
                f"**{profile.wins}W–{profile.losses}L**"
            )
        return "\n".join(lines) or f"No {label.lower()} players."

    embed = discord.Embed(
        title=f"🏁 Series Complete · Scrim #{match.match_number}",
        description=(
            f"{winner_emoji} **{winner.value.title()} wins the series**  ·  "
            f"**{match.orange_score}–{match.blue_score}**"
        ),
        color=COLOR_ORANGE if winner == TeamSide.ORANGE else COLOR_BLURPLE,
    )
    embed.add_field(name=f"🏆 Winners · {winner.value.title()}", value=rows(winners, "Winners"), inline=False)
    embed.add_field(name=f"📊 Other team · {loser_label}", value=rows(losers, "Losers"), inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT}  |  Match ID: {match.match_id}  |  MMR changes: 7–13 based on team strength")
    return [embed]
