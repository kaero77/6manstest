import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    token: str
    dev_guild_id: int | None
    queue_size: int
    bot_channel_id: int


def load_config() -> Config:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise ValueError("DISCORD_TOKEN is required in .env")

    dev_guild_id = _read_optional_int("GUILD_ID")
    if dev_guild_id is not None and dev_guild_id <= 0:
        raise ValueError("GUILD_ID must be a positive Discord server ID when set")

    queue_size = _read_int("QUEUE_SIZE", 6)
    if queue_size < 2 or queue_size % 2 != 0:
        raise ValueError("QUEUE_SIZE must be an even number >= 2")

    bot_channel_id = _read_int("BOT_CHANNEL_ID", 1513937364106477650)
    if bot_channel_id <= 0:
        raise ValueError("BOT_CHANNEL_ID must be a positive Discord channel ID")

    return Config(
        token=token,
        dev_guild_id=dev_guild_id,
        queue_size=queue_size,
        bot_channel_id=bot_channel_id,
    )


def _read_optional_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number") from exc


def _read_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number") from exc
