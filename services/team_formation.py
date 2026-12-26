import random

from models.match import ActiveMatch, MatchState, TeamSide
from models.matchmaker import balance_teams, valid_splits
from models.queue import QueuedPlayer


def apply_balanced_teams(match: ActiveMatch) -> None:
    balanced = balance_teams(match.players)
    match.team_orange = balanced.team_a
    match.team_blue = balanced.team_b


def start_captain_draft(match: ActiveMatch) -> None:
    shuffled = list(match.players)
    random.shuffle(shuffled)
    match.captain_orange_id = shuffled[0].user_id
    match.captain_blue_id = shuffled[1].user_id
    match.team_orange = [shuffled[0]]
    match.team_blue = [shuffled[1]]
    match.draft_pool = shuffled[2:]
    match.draft_turn = TeamSide.ORANGE
    match.draft_picks_remaining = len(match.draft_pool)
    match.state = MatchState.DRAFTING


def draft_pick(match: ActiveMatch, picker_id: int, picked: QueuedPlayer) -> str | None:
    """Returns error message or None on success."""
    if match.state != MatchState.DRAFTING:
        return "Draft is not active."
    if picked not in match.draft_pool:
        return "That player is not available."

    expected_captain = (
        match.captain_orange_id if match.draft_turn == TeamSide.ORANGE else match.captain_blue_id
    )
    if picker_id != expected_captain:
        return "It is not your turn to pick."

    if match.draft_turn == TeamSide.ORANGE:
        match.team_orange.append(picked)
    else:
        match.team_blue.append(picked)
    match.draft_pool.remove(picked)
    match.draft_picks_remaining -= 1

    if match.draft_pool:
        match.draft_turn = TeamSide.BLUE if match.draft_turn == TeamSide.ORANGE else TeamSide.ORANGE
    return None


def randomize_teams(match: ActiveMatch) -> None:
    if any(p.party_id is not None for p in match.players):
        split = random.choice(list(valid_splits(match.players)))
        match.team_orange, match.team_blue = split.team_a, split.team_b
        return
    shuffled = list(match.players)
    random.shuffle(shuffled)
    mid = len(shuffled) // 2
    match.team_orange = shuffled[:mid]
    match.team_blue = shuffled[mid:]


def start_choose_teams(match: ActiveMatch) -> None:
    match.team_picks = {}
    match.team_orange = []
    match.team_blue = []
    match.state = MatchState.CHOOSING


def choose_team_side(match: ActiveMatch, user_id: int, side: TeamSide) -> str | None:
    if match.state != MatchState.CHOOSING:
        return "Team selection is not active."
    if user_id not in match.all_player_ids:
        return "You are not in this match."
    if user_id in match.team_picks:
        return "You already picked a team."

    orange_count = sum(1 for s in match.team_picks.values() if s == TeamSide.ORANGE)
    blue_count = sum(1 for s in match.team_picks.values() if s == TeamSide.BLUE)
    team_size = len(match.players) // 2

    if side == TeamSide.ORANGE and orange_count >= team_size:
        return "Orange team is full."
    if side == TeamSide.BLUE and blue_count >= team_size:
        return "Blue team is full."

    match.team_picks[user_id] = side
    player = match.player_by_id(user_id)
    if player is None:
        return "Player not found."

    if side == TeamSide.ORANGE:
        match.team_orange.append(player)
    else:
        match.team_blue.append(player)
    return None


def choose_teams_complete(match: ActiveMatch) -> bool:
    team_size = len(match.players) // 2
    return len(match.team_orange) == team_size and len(match.team_blue) == team_size


def fill_remaining_slots(match: ActiveMatch) -> None:
    if match.state == MatchState.TEAM_SELECT:
        randomize_teams(match)
        return
    assigned = match.team_orange + match.team_blue
    remaining = [p for p in match.players if p not in assigned]
    random.shuffle(remaining)
    split = len(match.players) // 2 - len(match.team_orange)
    match.team_orange.extend(remaining[:split])
    match.team_blue.extend(remaining[split:])
