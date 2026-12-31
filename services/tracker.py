"""Parse Rocket League Tracker links without requesting user-supplied URLs."""

import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit


def tracker_url(raw: str) -> str:
    raw = raw.strip().removeprefix("<").removesuffix(">")
    if len(raw) > 512 or not raw.lower().startswith("https://"):
        raise ValueError("Expected a Tracker profile URL")
    url = urlsplit(raw)
    match = re.fullmatch(
        r"/rocket-league/profile/(epic|steam|psn|xbl)/([^/]+)(?:/overview)?/?",
        url.path, re.IGNORECASE,
    )
    if url.netloc.lower() != "rocketleague.tracker.network" or not match:
        raise ValueError("Invalid Tracker host or profile path")
    platform, identifier = match.groups()
    name = unicodedata.normalize("NFC", unquote(identifier, errors="strict")).strip()
    if (not 1 <= len(name) <= 64 or name in {".", ".."}
            or any(c in "/\\%?#" or unicodedata.category(c).startswith("C") for c in name)):
        raise ValueError("Invalid Tracker account identifier")
    if platform.lower() == "steam" and not re.fullmatch(r"[0-9]{17}", name):
        raise ValueError("Steam links must use the 17-digit Steam ID, not a custom name.")
    return f"https://rocketleague.tracker.network/rocket-league/profile/{platform.lower()}/{quote(name, safe='')}/overview"


def tracker_key(url: str) -> str:
    """Compare canonical account paths without case or encoding differences."""
    return unquote(tracker_url(url)).casefold()


def approved_tracker(profile):
    """Only a staff-approved, current submission can identify a queued player."""
    if (profile.pending_tracker_url or not profile.tracker_url or not profile.tracker_verified_by
            or profile.tracker_verified_by == profile.user_id or not (profile.rl_name or "").strip()):
        return None
    try:
        return tracker_url(profile.tracker_url)
    except ValueError:
        return None
