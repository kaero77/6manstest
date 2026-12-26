# Deployment and data recovery

The repository does not select a hosting provider. Run the bot as one managed
process on a host that supports a persistent writable volume. Store
`DISCORD_TOKEN` in the host's secret manager, and provide `GUILD_ID`,
`QUEUE_SIZE`, and `BOT_CHANNEL_ID` as environment variables. Do not commit a
real `.env` file or a `data/` directory.

Run `python bot.py` under the provider's process supervisor with automatic
restart after non-zero exit. The bot logs startup, command-sync, and operational
errors through Python logging; review those logs after each deployment. The bot
has no HTTP health endpoint, so process liveness is the available health signal.

## Backups

From the repository directory, create an online snapshot with:

```powershell
python scripts/data_backup.py create
```

This snapshots SQLite through SQLite's backup API and copies the JSON stores
into a timestamped archive under `backups/`. Store those archives outside the
bot host and keep a retention policy appropriate for the league.

To restore, stop the bot first, then run:

```powershell
python scripts/data_backup.py restore backups/6mans-data-YYYYMMDDTHHMMSSZ.zip
```

Restart the bot and review startup logs and profiles before reopening queues.
The backup is a consistent snapshot of each file; it is not a cross-store
transaction across player, guild, and match-history JSON. Queues and active
matches are in memory and are not included. Test restore on a copy before
depending on it for production recovery.

## Current operational limits

- `BOT_CHANNEL_ID` defaults to `1513937364106477650`; channel behavior is only
  live after the allowlist pull request is merged and deployed.
- Queue members and active matches are lost on process restart. Temporary voice
  channels can require manual cleanup after a crash.
- Match results use winner votes. Series score reporting is not implemented.
- Ping cooldowns are process-local and reset after restart.
- Test-guild permissions, Discord intents, command sync, and restore behavior
  still require live verification.
