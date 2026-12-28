"""Offline, guild-scoped preview/export of verified Tracker links. Never posts."""
import argparse
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5


def verified_links(data, guild_id):
    gid = str(guild_id)
    for uid, profile in data.items():
        if not uid.isdecimal() or not isinstance(profile, dict):
            continue
        approvals = profile.get("tracker_approved_at", {})
        if not approvals.get(gid) or profile.get("pending_tracker_url"):
            continue
        if not (profile.get("tracker_verified_by") and profile.get("tracker_url") and profile.get("rl_name")):
            continue
        # Only include a current link if the last approval belongs to this guild.
        if any(other != gid and timestamp >= approvals[gid] for other, timestamp in approvals.items()):
            continue
        yield {"type": "player_link", "guild_id": gid, "discord_id": uid,
               "event_id": uuid5(NAMESPACE_URL, f"sixmans/{gid}/{uid}/{approvals[gid]}").hex,
               "tracker_url": profile["tracker_url"], "rl_name": profile["rl_name"], "test": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guild_id", type=int)
    parser.add_argument("--write", action="store_true", help="Write a private, test-only JSON file under data/")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / "data"
    data = json.loads((root / "players.json").read_text(encoding="utf8"))
    links = list(verified_links(data, args.guild_id))
    print(f"{len(links)} eligible player links. No network requests.")
    if args.write:
        path = root / f"verified-links-{args.guild_id}.json"
        with path.open("x", encoding="utf8") as output:
            json.dump(links, output, indent=2)
        print(f"Private test export written to {path}")


if __name__ == "__main__":
    main()
