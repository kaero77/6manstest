"""
SSA 6 Mans — MMR-based Rank Role Store
Maps MMR thresholds to Discord roles per guild.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class MmrTier:
    rank_name: str
    min_mmr: int
    max_mmr: int
    role_id: int


@dataclass
class GuildRankConfig:
    tiers: list[dict] = field(default_factory=list)


class RankRolesStore:
    """JSON-backed store for MMR-based rank role tiers per guild."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._guilds: dict[int, GuildRankConfig] = {}
        self._load()

    def _cfg(self, guild_id: int) -> GuildRankConfig:
        if guild_id not in self._guilds:
            self._guilds[guild_id] = GuildRankConfig()
        return self._guilds[guild_id]

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for gid_str, cfg in data.items():
                self._guilds[int(gid_str)] = GuildRankConfig(
                    tiers=cfg.get("tiers", []),
                )
        except (json.JSONDecodeError, OSError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            str(gid): {"tiers": cfg.tiers}
            for gid, cfg in self._guilds.items()
        }
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def set_tier(self, guild_id: int, rank_name: str, min_mmr: int, max_mmr: int, role_id: int) -> None:
        """Add or update an MMR tier."""
        cfg = self._cfg(guild_id)
        existing = [t for t in cfg.tiers if t.get("rank_name") == rank_name]
        entry = {
            "rank_name": rank_name,
            "min_mmr": min_mmr,
            "max_mmr": max_mmr,
            "role_id": role_id,
        }
        if existing:
            existing[0].update(entry)
        else:
            cfg.tiers.append(entry)
        self._save()

    def remove_tier(self, guild_id: int, rank_name: str) -> bool:
        cfg = self._cfg(guild_id)
        before = len(cfg.tiers)
        cfg.tiers = [t for t in cfg.tiers if t.get("rank_name") != rank_name]
        if len(cfg.tiers) < before:
            self._save()
            return True
        return False

    def find_tier(self, guild_id: int, mmr: int) -> dict | None:
        """Find the tier the given MMR falls into, or None."""
        cfg = self._cfg(guild_id)
        for t in sorted(cfg.tiers, key=lambda x: x.get("min_mmr", 0), reverse=True):
            if t.get("min_mmr", 0) <= mmr <= t.get("max_mmr", 9999):
                return t
        return None

    def all_tiers(self, guild_id: int) -> list[dict]:
        return list(self._cfg(guild_id).tiers)

    def all_tier_role_ids(self, guild_id: int) -> set[int]:
        return {t["role_id"] for t in self._cfg(guild_id).tiers}


