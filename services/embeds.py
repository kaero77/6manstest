from datetime import UTC, timedelta

import discord

from models.match import ActiveMatch, TeamSide
from models.player_store import PlayerProfile, PlayerStore
from models.promotion import PromotionStatus
from models.seasons import season_values
from services.scrim_channels import format_team_list

FOOTER_TEXT = "Made by Kayvee • Pyn • Caleb | SSA 6 Mans"
COLOR_BLURPLE = 0x5865F2
COLOR_CHARCOAL = 0x2B2D31
COLOR_CRIMSON = 0xED4245
COLOR_ORANGE = 0xF39C12
RANK_COLORS = {
    "UNIVERSAL": 0x5865F2,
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


def apply_branding(
    embed: discord.Embed,
    section: str = "COMPETITIVE",
    *,
    footer_text: str | None = None,
) -> discord.Embed:
    """Apply the shared credit footer without adding another heading line."""
    embed.set_footer(text=footer_text or FOOTER_TEXT)
    return embed


def _apply_footer(embed: discord.Embed, section: str = "MATCH") -> None:
    apply_branding(embed, section)


def lobby_ready_embed(match: ActiveMatch) -> discord.Embed:
    ready = set(match.ready_players)
    rows = []
    for player in match.players:
        marker = "✅" if player.user_id in ready else "◌"
        rows.append(f"{marker} <@{player.user_id}>  ·  Rank **{player.rank.value}**  ·  {player.mmr:,} MMR")

    embed = discord.Embed(
        title=f"Match Lobby  ·  #{match.match_number}",
        description="Join the lobby voice channel below. Your status updates automatically.",
        color=COLOR_BLURPLE,
    )
    status = f"**{len(ready)} / {len(match.players)} checked in**"
    next_step = (
        "All players are here. Team selection is starting."
        if match.all_ready
        else f"Waiting for the remaining players · lobby closes {_lobby_deadline_text(match)}"
    )
    embed.add_field(name="VOICE CHECK", value=f"{status}\n{next_step}", inline=False)
    embed.add_field(name="PLAYERS", value="\n".join(rows) or "No players", inline=False)
    if match.text_channel_id:
        embed.add_field(name="MATCH ROOM", value=f"<#{match.text_channel_id}>", inline=True)
    if match.lobby_voice_id:
        embed.add_field(name="LOBBY VOICE", value=f"<#{match.lobby_voice_id}>", inline=True)
    _apply_footer(embed, "MATCH LOBBY")
    return embed


def _lobby_deadline_text(match: ActiveMatch) -> str:
    deadline = match.voice_check_deadline_at
    if deadline is None:
        deadline = match.created_at + timedelta(minutes=5)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return f"<t:{int(deadline.timestamp())}:R>."


def _vote_meter(count: int, required: int) -> str:
    filled = min(count, required)
    return f"**{count} / {required}**  `{'■' * filled}{'□' * (required - filled)}`"


def team_vote_embed(match: ActiveMatch, *, deadline: int | None = None, outcome: str | None = None) -> discord.Embed:
    counts = match.team_vote_counts()
    total = len(match.players)
    required = total // 2 + 1
    voted_ids = set(match.team_votes.keys())
    remaining = total - len(voted_ids)

    player_list = "\n".join(
        f"`{i + 1:02}` <@{p.user_id}>  ·  {p.rank.value}  ·  {p.mmr:,} MMR"
        for i, p in enumerate(match.players)
    )

    status = "Choose how to split teams. A majority starts team selection early."
    if outcome:
        status = f"**Vote closed**  ·  {outcome}"
    elif deadline is not None:
        status = (f"Closes <t:{deadline}:T>  ·  <t:{deadline}:R>\n"
                  "No majority by the deadline? Teams are randomized.")
    embed = discord.Embed(
        title=f"Choose Team Format  ·  {len(voted_ids)}/{total} voted",
        description=(
            f"{status}\n"
            f"Match `{match.match_id}`"
        ),
        color=COLOR_ORANGE if deadline and not outcome else COLOR_BLURPLE,
    )
    has_parties = any(p.party_id is not None for p in match.players)
    choices = [
        ("BALANCED", "⚖️", counts["balance"]),
        ("CAPTAINS", "👑", counts["captains"]),
        ("RANDOM", "🎲", counts["randomize"]),
        ("CHOOSE SIDES", "🧭", counts["choose"]),
    ]
    if has_parties:
        choices = [choice for choice in choices if choice[0] in {"BALANCED", "RANDOM"}]
        embed.description += "\nParty members stay together; only balanced and random teams are available."
    if not outcome:
        embed.description += f"  ·  **{required} votes to win**  ·  {remaining} remaining"
    embed.add_field(
        name="TEAM FORMATS",
        value="\n".join(f"{_vote_meter(count, required)}  {emoji} **{label}**"
                         for label, emoji, count in choices),
        inline=False,
    )
    embed.add_field(name="PLAYERS", value=player_list or "No players", inline=True)
    _apply_footer(embed, "TEAM SELECTION")
    return embed


def draft_embed(match) -> discord.Embed:
    pool = "\n".join(f"<@{p.user_id}> — {p.mmr} MMR" for p in match.draft_pool) or "No players left."
    turn = match.draft_turn.value.title() if match.draft_turn else "Done"
    captain = match.captain_orange_id if match.draft_turn == TeamSide.ORANGE else match.captain_blue_id
    side_emoji = "🟧" if match.draft_turn == TeamSide.ORANGE else "🟦"
    embed = discord.Embed(
        title="Captains Draft",
        description=f"{side_emoji} **{turn} team's turn**  ·  Captain <@{captain}>",
        color=COLOR_BLURPLE,
    )
    embed.add_field(name="ORANGE", value=format_team_list(match.team_orange, "Orange") or "—", inline=True)
    embed.add_field(name="BLUE", value=format_team_list(match.team_blue, "Blue") or "—", inline=True)
    embed.add_field(name="AVAILABLE PICKS", value=pool, inline=False)
    _apply_footer(embed, "TEAM SELECTION")
    return embed


def match_ready_embed(match) -> discord.Embed:
    embed = discord.Embed(
        title="Teams Locked  ·  Match Ready",
        description=(
            f"Match `{match.match_id}` is ready. Join your team's voice channel and begin the series."
        ),
        color=COLOR_BLURPLE,
    )
    embed.add_field(name="ORANGE TEAM", value=format_team_list(match.team_orange, "Orange") or "—", inline=True)
    embed.add_field(name="BLUE TEAM", value=format_team_list(match.team_blue, "Blue") or "—", inline=True)
    embed.add_field(
        name="SERIES ROOM",
        value=f"Chat <#{match.text_channel_id}>  ·  Orange <#{match.voice_orange_id}>  ·  Blue <#{match.voice_blue_id}>",
        inline=False,
    )
    _apply_footer(embed, "MATCH IN PROGRESS")
    return embed


def private_match_embed(match: ActiveMatch) -> discord.Embed:
    embed = discord.Embed(
        title="Private Match Info",
        description=(
            f"**Name**  `{match.private_match_name}`\n"
            f"**Password**  `{match.private_match_password}`"
        ),
        color=COLOR_BLURPLE,
    )
    return apply_branding(embed, "PRIVATE MATCH")


def winner_vote_embed(match, votes_required: int) -> discord.Embed:
    orange_voters = [uid for uid, v in match.winner_votes.items() if v == TeamSide.ORANGE]
    blue_voters = [uid for uid, v in match.winner_votes.items() if v == TeamSide.BLUE]
    orange_voters_text = " ".join(f"<@{uid}>" for uid in orange_voters) or "None"
    blue_voters_text = " ".join(f"<@{uid}>" for uid in blue_voters) or "None"

    complete = match.state.value == "finalizing"
    title = (
        f"Series Complete · {match.orange_score} – {match.blue_score}"
        if complete
        else f"Game {match.current_game_number} · Confirm Winner · {len(match.winner_votes)}/{len(match.players)} voted"
    )
    description = (
        f"Match `{match.match_id}` · {match.orange_score} – {match.blue_score}"
        if complete
        else (
            f"Match `{match.match_id}`  ·  Series **{match.orange_score} – {match.blue_score}**\n"
            f"Vote for this game. **{votes_required} matching votes** confirm it; first to 3 wins the series.\n"
            f"🟧 **Orange**  {_vote_meter(match.orange_vote_count(), votes_required)}\n"
            f"🟦 **Blue**  {_vote_meter(match.blue_vote_count(), votes_required)}"
        )
    )
    embed = discord.Embed(
        title=title,
        description=description,
        color=COLOR_BLURPLE,
    )
    if not complete:
        embed.add_field(
            name=f"ORANGE  ·  {match.orange_vote_count()} votes",
            value=f"{_vote_meter(match.orange_vote_count(), votes_required)}\n{orange_voters_text}",
            inline=True,
        )
        embed.add_field(
            name=f"BLUE  ·  {match.blue_vote_count()} votes",
            value=f"{_vote_meter(match.blue_vote_count(), votes_required)}\n{blue_voters_text}",
            inline=True,
        )
        embed.add_field(name="SERIES TEAMS", value=(
            f"**Orange**  {format_team_list(match.team_orange, 'Orange') or '—'}\n"
            f"**Blue**  {format_team_list(match.team_blue, 'Blue') or '—'}"
        ), inline=False)
    _apply_footer(embed, "RESULT CONFIRMATION")
    return embed


def rank_card_embed(
    user: discord.User | discord.Member,
    profile: PlayerProfile,
    position: int | None,
    status: PromotionStatus,
) -> discord.Embed:
    embed = discord.Embed(
        title=f"{user.display_name}  ·  Rank {profile.rank.value}",
        description=status.reason or "Your competitive profile and season snapshot.",
        color=RANK_COLORS.get(profile.rank.value, COLOR_BLURPLE),
    )
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="CURRENT RATING", value=f"**{profile.effective_mmr:,} MMR**\nPeak {profile.peak_mmr:,}", inline=True)
    embed.add_field(name="LEADERBOARD", value=f"**#{position}**" if position else "Unranked", inline=True)
    embed.add_field(name="CAREER RECORD", value=f"**{profile.wins}W – {profile.losses}L**\n{_winrate(profile):.1f}% win rate", inline=True)
    embed.add_field(name="STREAK", value=f"**{_streak_text(profile)}**\nBest W{profile.best_win_streak}", inline=True)
    embed.add_field(name="RANK CHECK", value=f"{profile.checked_mmr:,} MMR" if profile.rank_checked else "Manual / unset", inline=True)
    games, wins, losses, delta = season_values(profile)
    embed.add_field(name="CURRENT SEASON", value=f"**{wins}W – {losses}L**  ·  {delta:+d} MMR  ·  {games} games", inline=True)
    embed.add_field(
        name="CAREER TOTAL",
        value=f"**{profile.career_wins}W – {profile.career_losses}L**  ·  {profile.career_games} games",
        inline=True,
    )
    if profile.tracker_url:
        name = discord.utils.escape_markdown(profile.rl_name or "Unknown")
        embed.add_field(name="ROCKET LEAGUE", inline=False,
                        value=f"{name} | [Tracker]({profile.tracker_url}) | Last verified 2v2 {profile.tracker_2v2_mmr} MMR")
    if profile.pending_tracker_url:
        embed.add_field(name="AWAITING STAFF REVIEW", value=f"[Submitted Tracker]({profile.pending_tracker_url})", inline=False)
    _apply_footer(embed, "PLAYER PROFILE")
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
            after = profile.mmr_for_rank(player.rank)
            delta = after - before
            direction = f"+{delta}" if delta >= 0 else str(delta)
            rank = profile.rank.value if profile.rank else "?"
            lines.append(
                f"<@{player.user_id}>  ·  Rank {rank}  ·  **{after:,} {player.rank.value.title()} MMR** ({direction})  ·  "
                f"**{profile.wins}W–{profile.losses}L**"
            )
        return "\n".join(lines) or f"No {label.lower()} players."

    embed = discord.Embed(
        title=f"🏁 Series Complete · Scrim #{match.match_number}",
        description=(
            f"{winner_emoji} **{winner.value.title()} wins the series**"
            + (f"  ·  **{match.orange_score}–{match.blue_score}**" if match.orange_score + match.blue_score else "")
        ),
        color=COLOR_ORANGE if winner == TeamSide.ORANGE else COLOR_BLURPLE,
    )
    embed.add_field(name=f"🏆 Winners · {winner.value.title()}", value=rows(winners, "Winners"), inline=False)
    embed.add_field(name=f"📊 Other team · {loser_label}", value=rows(losers, "Losers"), inline=False)
    apply_branding(
        embed,
        "SERIES RESULTS",
        footer_text=f"{FOOTER_TEXT}  ·  Match {match.match_id}  ·  MMR change: 7–13 based on team strength",
    )
    return [embed]
