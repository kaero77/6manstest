import json
import os
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from models.json_storage import write_json_atomic
from models.ranks import Rank


@dataclass
class GuildConfig:
    rank_roles: dict[str, int] = field(default_factory=dict)
    scrim_channels: set[int] = field(default_factory=set)
    queue_panels: dict[int, int] = field(default_factory=dict)
    scrim_category_id: int | None = None
    match_counters: dict[int, int] = field(default_factory=dict)
    channel_rank_links: dict[int, int] = field(default_factory=dict)
    staff_role_id: int | None = None
    staff_overwrites: dict[str, dict[str, bool | None]] = field(default_factory=dict)
    tracker_cooldown_minutes: int = 0
    tracker_link_id: int | None = None
    tracker_staff_id: int | None = None
    ping_buttons: dict[int, dict] = field(default_factory=dict)


class GuildStore:
    WINNER_VOTES_REQUIRED = 4

    def __init__(self, path: Path) -> None:
        self.path = path
        self._guilds: dict[int, GuildConfig] = {}
        self._load()

    def _config(self, guild_id: int) -> GuildConfig:
        if guild_id not in self._guilds:
            self._guilds[guild_id] = GuildConfig()
        return self._guilds[guild_id]

    def _load(self) -> None:
        load_path = self.path
        if not load_path.exists():
            legacy = self.path.parent / "guild.json"
            if legacy.exists():
                load_path = legacy
            else:
                return

        try:
            data = json.loads(load_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"Guild config at {load_path} is unreadable; preserve it and restore a backup") from exc
        if not isinstance(data, dict):
            raise TypeError(f"Guild config at {load_path} must be a JSON object; preserve it and restore a backup")

        # Migrate old single-server format.
        if "rank_roles" in data or "scrim_channels" in data:
            migrate_id = int(os.getenv("GUILD_ID", "0")) or 0
            if migrate_id:
                self._guilds[migrate_id] = self._parse_config(data)
                self._save()
            return

        for guild_id_str, cfg in data.items():
            self._guilds[int(guild_id_str)] = self._parse_config(cfg)

    @staticmethod
    def _parse_config(data: dict) -> GuildConfig:
        cat = data.get("scrim_category_id")
        raw_links = data.get("channel_rank_links", {})
        raw_pings = data.get("ping_buttons", {})
        raw_rank_roles = {str(k): int(v) for k, v in data.get("rank_roles", {}).items()}
        if "E" in raw_rank_roles:
            d_role = raw_rank_roles.setdefault(Rank.D.value, raw_rank_roles["E"])
            raw_links = {cid: d_role if int(role) == raw_rank_roles["E"] else role
                         for cid, role in raw_links.items()}
            raw_rank_roles.pop("E", None)
        return GuildConfig(
            rank_roles=raw_rank_roles,
            scrim_channels={int(c) for c in data.get("scrim_channels", [])},
            queue_panels={int(k): int(v) for k, v in data.get("queue_panels", {}).items()},
            scrim_category_id=int(cat) if cat else None,
            match_counters={int(k): int(v) for k, v in data.get("match_counters", {}).items()},
            channel_rank_links={int(k): int(v) for k, v in raw_links.items()},
            staff_role_id=data.get("staff_role_id"),
            staff_overwrites=data.get("staff_overwrites", {}),
            tracker_cooldown_minutes=int(data.get("tracker_cooldown_minutes", 0)),
            tracker_link_id=data.get("tracker_link_id"),
            tracker_staff_id=data.get("tracker_staff_id"),
            ping_buttons={int(k): v for k, v in raw_pings.items()},
        )

    def _save(self) -> None:
        payload = {}
        for guild_id, cfg in self._guilds.items():
            payload[str(guild_id)] = {
                "rank_roles": cfg.rank_roles,
                "scrim_channels": sorted(cfg.scrim_channels),
                "queue_panels": {str(k): v for k, v in cfg.queue_panels.items()},
                "scrim_category_id": cfg.scrim_category_id,
                "match_counters": {str(k): v for k, v in cfg.match_counters.items()},
                "channel_rank_links": {str(k): v for k, v in cfg.channel_rank_links.items()},
                "staff_role_id": cfg.staff_role_id,
                "staff_overwrites": cfg.staff_overwrites,
                "tracker_cooldown_minutes": cfg.tracker_cooldown_minutes,
                "tracker_link_id": cfg.tracker_link_id,
                "tracker_staff_id": cfg.tracker_staff_id,
                "ping_buttons": {str(k): v for k, v in cfg.ping_buttons.items()},
            }
        write_json_atomic(self.path, payload)

    def set_rank_role(self, guild_id: int, rank: Rank, role_id: int) -> None:
        self._config(guild_id).rank_roles[rank.value] = role_id
        self._save()

    def remove_rank_role(self, guild_id: int, rank: Rank) -> None:
        self._config(guild_id).rank_roles.pop(rank.value, None)
        self._save()

    def get_rank_role(self, guild_id: int, rank: Rank) -> int | None:
        return self._config(guild_id).rank_roles.get(rank.value)

    def all_rank_roles(self, guild_id: int) -> dict[str, int]:
        return dict(self._config(guild_id).rank_roles)

    def staff_role(self, guild_id: int) -> int | None:
        return self._config(guild_id).staff_role_id

    def staff_overwrites(self, guild_id: int) -> dict:
        return dict(self._config(guild_id).staff_overwrites)

    def save_staff_access(self, guild_id: int, role_id: int | None, records: dict) -> None:
        cfg = self._config(guild_id)
        previous = cfg.staff_role_id, cfg.staff_overwrites
        cfg.staff_role_id, cfg.staff_overwrites = role_id, dict(records)
        try:
            self._save()
        except OSError:
            cfg.staff_role_id, cfg.staff_overwrites = previous
            raise

    def tracker_cooldown(self, guild_id: int) -> int:
        return self._config(guild_id).tracker_cooldown_minutes

    def set_tracker_cooldown(self, guild_id: int, minutes: int) -> None:
        cfg = self._config(guild_id)
        previous = cfg.tracker_cooldown_minutes
        cfg.tracker_cooldown_minutes = minutes
        try:
            self._save()
        except OSError:
            cfg.tracker_cooldown_minutes = previous
            raise

    def tracker_channels(self, guild_id: int) -> tuple[int | None, int | None]:
        cfg = self._config(guild_id)
        return cfg.tracker_link_id, cfg.tracker_staff_id

    def set_tracker_channels(self, guild_id: int, link: int | None, staff: int | None) -> None:
        cfg = self._config(guild_id)
        if (link is None) != (staff is None) or (staff and (link == staff or staff in cfg.scrim_channels)):
            raise ValueError("Choose separate channels and keep staff review outside enabled queues.")
        previous = self.tracker_channels(guild_id)
        cfg.tracker_link_id, cfg.tracker_staff_id = link, staff
        try:
            self._save()
        except OSError:
            cfg.tracker_link_id, cfg.tracker_staff_id = previous
            raise

    def add_scrim_channel(self, guild_id: int, channel_id: int) -> None:
        if channel_id == self._config(guild_id).tracker_staff_id:
            raise ValueError("Choose another channel. This one is reserved for Tracker review.")
        channels = self._config(guild_id).scrim_channels
        if channel_id in channels:
            return
        channels.add(channel_id)
        try:
            self._save()
        except OSError:
            channels.discard(channel_id)
            raise

    def forget_deleted_queue(self, guild_id: int, channel_id: int) -> None:
        """Drop queue-specific settings together, only after Discord confirms deletion."""
        previous = self._config(guild_id)
        if channel_id not in previous.scrim_channels:
            return
        cfg = deepcopy(previous)
        cfg.scrim_channels.remove(channel_id)
        for mapping in (cfg.queue_panels, cfg.match_counters, cfg.channel_rank_links, cfg.ping_buttons):
            mapping.pop(channel_id, None)
        cfg.staff_overwrites = {k: v for k, v in cfg.staff_overwrites.items()
                                if not k.endswith(f":{channel_id}")}
        self._guilds[guild_id] = cfg
        try:
            self._save()
        except OSError:
            self._guilds[guild_id] = previous
            raise

    def remove_scrim_channel(self, guild_id: int, channel_id: int) -> None:
        cfg = self._config(guild_id)
        if channel_id not in cfg.scrim_channels:
            return
        cfg.scrim_channels.remove(channel_id)
        panel = cfg.queue_panels.pop(channel_id, None)
        try:
            self._save()
        except OSError:
            cfg.scrim_channels.add(channel_id)
            if panel is not None:
                cfg.queue_panels[channel_id] = panel
            raise

    def is_scrim_channel(self, guild_id: int, channel_id: int) -> bool:
        cfg = self._guilds.get(guild_id)
        return cfg is not None and channel_id in cfg.scrim_channels

    def list_scrim_channels(self, guild_id: int) -> list[int]:
        return sorted(self._config(guild_id).scrim_channels)

    def set_queue_panel(self, guild_id: int, channel_id: int, message_id: int) -> None:
        self._config(guild_id).queue_panels[channel_id] = message_id
        self._save()

    def get_queue_panel(self, guild_id: int, channel_id: int) -> int | None:
        return self._config(guild_id).queue_panels.get(channel_id)

    def all_guild_ids(self) -> list[int]:
        return list(self._guilds.keys())

    def all_queue_panels(self, guild_id: int | None = None) -> dict[int, int]:
        if guild_id is not None:
            return dict(self._config(guild_id).queue_panels)
        panels: dict[int, int] = {}
        for cfg in self._guilds.values():
            panels.update(cfg.queue_panels)
        return panels

    def set_scrim_category(self, guild_id: int, category_id: int) -> None:
        self._config(guild_id).scrim_category_id = category_id
        self._save()

    def get_scrim_category(self, guild_id: int) -> int | None:
        return self._config(guild_id).scrim_category_id

    def set_channel_rank_link(self, guild_id: int, channel_id: int, role_id: int) -> None:
        links = self._config(guild_id).channel_rank_links
        previous = links.get(channel_id)
        links[channel_id] = role_id
        try:
            self._save()
        except OSError:
            if previous is None:
                del links[channel_id]
            else:
                links[channel_id] = previous
            raise

    def remove_channel_rank_link(self, guild_id: int, channel_id: int) -> bool:
        links = self._config(guild_id).channel_rank_links
        result = links.pop(channel_id, None)
        if result is not None:
            try:
                self._save()
            except OSError:
                links[channel_id] = result
                raise
            return True
        return False

    def get_channel_rank_link(self, guild_id: int, channel_id: int) -> int | None:
        return self._config(guild_id).channel_rank_links.get(channel_id)

    def all_channel_rank_links(self, guild_id: int) -> dict[int, int]:
        return dict(self._config(guild_id).channel_rank_links)

    def set_ping_button(self, guild_id: int, channel_id: int, role_id: int, cooldown_seconds: int) -> None:
        self._config(guild_id).ping_buttons[channel_id] = {
            "role_id": role_id,
            "cooldown": cooldown_seconds,
        }
        self._save()

    def remove_ping_button(self, guild_id: int, channel_id: int) -> bool:
        result = self._config(guild_id).ping_buttons.pop(channel_id, None)
        if result is not None:
            self._save()
            return True
        return False

    def get_ping_button(self, guild_id: int, channel_id: int) -> dict | None:
        return self._config(guild_id).ping_buttons.get(channel_id)

    def get_ping_buttons(self, guild_id: int) -> dict[int, dict]:
        return dict(self._config(guild_id).ping_buttons)

    def next_match_number(self, guild_id: int, channel_id: int) -> int:
        cfg = self._config(guild_id)
        n = cfg.match_counters.get(channel_id, 0) + 1
        cfg.match_counters[channel_id] = n
        self._save()
        return n
