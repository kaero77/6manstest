import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    token: str
    dev_guild_id: int | None
    queue_size: int


def load_config() -> Config:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise ValueError("DISCORD_TOKEN is required in .env")

    guild_raw = os.getenv("GUILD_ID", "").strip()
    dev_guild_id = int(guild_raw) if guild_raw else None

    queue_size = int(os.getenv("QUEUE_SIZE", "6"))
    if queue_size < 2 or queue_size % 2 != 0:
        raise ValueError("QUEUE_SIZE must be an even number >= 2")

    return Config(
        token=token,
        dev_guild_id=dev_guild_id,
        queue_size=queue_size,
    )
