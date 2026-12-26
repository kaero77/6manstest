# Deployment and data recovery

The repository does not select a hosting provider. Run the bot as one managed
process on a host that supports a persistent writable volume. Store
`DISCORD_TOKEN` in the host's secret manager, and provide `QUEUE_SIZE` and
`BOT_CHANNEL_ID` as environment variables. `GUILD_ID` is optional and only used
to migrate legacy single-server data. Do not commit a
real `.env` file or a `data/` directory.

Run `python bot.py` under the provider's process supervisor with automatic
restart after non-zero exit. The bot logs startup, command-sync, and operational
errors through Python logging; review those logs after each deployment. The bot
has no HTTP health endpoint, so process liveness is the available health signal.
The bot holds `data/bot.lock` while it runs and rejects a second process using
the same local data directory. Separate hosts with separate local data volumes
are not coordinated by this lock; keep one managed bot process for the guild.

## Backups

From the repository directory, create an online snapshot with:

```powershell
python scripts/data_backup.py create --keep-days 30
```

This snapshots SQLite through SQLite's backup API and copies the JSON stores
into a timestamped archive under `backups/`. Each run removes only expired
`6mans-data-*.zip` archives older than 30 days in that output directory; other
files are left alone. Schedule this command with the selected host's scheduler
to create recurring backups and apply retention. Store archives outside the bot
host.

To restore, stop the bot first, then run:

```powershell
python scripts/data_backup.py restore backups/6mans-data-YYYYMMDDTHHMMSSZ.zip
```

Restart the bot and review startup logs and profiles before reopening queues.
The backup is a consistent snapshot of each file; it is not a cross-store
transaction across player, guild, and match-history JSON. Queue rosters and
active-match recovery journals live in the QueueManager SQLite file and are
included in the backup. A bot restart restores valid waiting queues, but cancels
interrupted matches and retries tracked temporary-channel cleanup. Test restore
on a copy before depending on it for production recovery.

## Current operational limits

- `BOT_CHANNEL_ID` defaults to `1513937364106477650`; channel behavior is only
  enforced by the code. A deployed bot still needs a real-guild check to verify
  that the configured channel ID and Discord permission overwrites are correct.
- Waiting queue rosters are restored from SQLite after restart. Interrupted
  matches are cancelled rather than resumed; cleanup retries tracked temporary
  channels and does not award MMR for an unfinished series.
- Results use a best-of-five series, first to three confirmed game votes. MMR is
  applied once when the series completes, and the final score is reported.
- Staff force-end, result revert, and dispute actions are logged with actor,
  reason, and timestamp in the existing QueueManager SQLite database. `/matchaudit`
  displays recent actions for a match.
- Ping cooldowns are process-local and reset after restart.
- Test-guild permissions, Discord intents, command sync, and restore behavior
  still require live verification.
- Schedule the backup command and a monthly restore drill with the selected
  host/provider; this repository does not configure a host-specific scheduler.
