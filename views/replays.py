"""Discord-native replay collection for completed series."""
import asyncio
import hashlib
import logging
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import discord

ROOT = Path("data/replays")
MAX_BYTES = 20 * 1024 * 1024
MAX_GAMES = 5
logger = logging.getLogger(__name__)
_busy = set()
_downloads = asyncio.Semaphore(3)


def can_upload(interaction, mid):
    if not interaction.guild_id or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", mid):
        return False
    cog = interaction.client.scrim_cog
    result = cog.match_history.get_result(mid)
    return bool(result and result["guild_id"] == interaction.guild_id
                and result["channel_id"] == interaction.channel_id
                and cog.guild_store.is_scrim_channel(interaction.guild_id, interaction.channel_id)
                and any(int(p["user_id"]) == interaction.user.id for p in result["players"]))


def stage_file(directory, raw):
    digest = hashlib.sha256(raw).hexdigest()
    path = directory / (digest + ".replay")
    path.write_bytes(raw)
    return path


async def collect(interaction, mid, files):
    if not can_upload(interaction, mid):
        return "Only players in this completed series can upload from its queue channel."
    if not 1 <= len(files) <= MAX_GAMES or any(
            not f.filename.lower().endswith(".replay") or not 0 < f.size <= MAX_BYTES for f in files):
        return "Choose 1 to 5 original .replay files, each up to 20 MB. No ZIP files."
    folder = ROOT / str(interaction.guild_id) / mid
    if folder in _busy:
        return "Someone is uploading for this series. Try again shortly."
    _busy.add(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        existing = {p.stem.split("-")[-1] for p in folder.iterdir()
                    if p.suffix in {".replay", ".sent"}}
        if len(existing) >= MAX_GAMES:
            return "All five replay slots are filled."
        with TemporaryDirectory(dir=folder) as tmp:
            pending = {}
            for attachment in files:
                async with _downloads:
                    raw = await attachment.read()
                    if len(raw) != attachment.size or b"TAGame.Replay" not in raw[:1024]:
                        return "A file does not look like a Rocket League replay. Check the files and retry."
                    path = await asyncio.to_thread(stage_file, Path(tmp), raw)
                    del raw
                if path.stem not in existing:
                    pending[path.stem] = path
            if not pending:
                return "These replays are already saved."
            if len(existing) + len(pending) > MAX_GAMES:
                return f"Only {MAX_GAMES - len(existing)} replay slots remain. Choose fewer files."
            if not can_upload(interaction, mid):
                return "This result is no longer available. Upload cancelled."
            for digest, path in pending.items():
                path.replace(folder / f"{interaction.user.id}-{digest}.replay")
            total = len(existing) + len(pending)
            return (f"Saved {len(pending)} new replay(s) locally for series `{mid}` "
                    f"({total} total). Include every game, even losses.")
    finally:
        _busy.discard(folder)


class ReplayModal(discord.ui.Modal, title="Upload Rocket League replays"):
    def __init__(self, mid):
        super().__init__(timeout=600)
        self.mid = mid
        self.files = discord.ui.FileUpload(min_values=1, max_values=MAX_GAMES)
        self.add_item(discord.ui.Label(
            text="Original .replay files",
            description="Include every game, even losses. Up to 5 files, 20 MiB each.",
            component=self.files))

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await collect(interaction, self.mid, self.files.values)
        except Exception:
            logger.exception("Replay collection failed for %s", self.mid)
            message = "Could not finish saving. Retry the same files. Duplicates are skipped."
        await interaction.followup.send(message, ephemeral=True)


class ReplayButton(discord.ui.DynamicItem[discord.ui.Button],
                   template=r"series:replays:(?P<mid>[a-zA-Z0-9_-]{1,48})"):
    def __init__(self, mid):
        self.mid = mid
        super().__init__(discord.ui.Button(label="Upload replays", style=discord.ButtonStyle.primary,
                                           custom_id=f"series:replays:{mid}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["mid"])

    async def callback(self, interaction):
        if not can_upload(interaction, self.mid):
            await interaction.response.send_message(
                "Only players in this completed series can upload from its queue channel.", ephemeral=True)
            return
        await interaction.response.send_modal(ReplayModal(self.mid))


def replay_view(mid):
    return discord.ui.View(timeout=None).add_item(ReplayButton(mid))
