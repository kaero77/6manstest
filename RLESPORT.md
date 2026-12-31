# rlesport.gg series delivery

## Activation

The archive and outgoing queue run even when delivery is off. Stop the previous bot
and back up the whole data directory before upgrading. Keep the SQLite database,
players file, pending journal and JSON buffer together when restoring a backup.
The first startup imports existing results into data/queue_manager.db before
refreshing data/match_history.json with the latest ten active series. Import is
repeatable. Previously pruned records cannot be reconstructed.

## Release checklist

Keep RLESPORT_ENABLED=0 and RLESPORT_LIVE_SOURCES empty until Ryan confirms the
website update is published and approves testing. Keep RLESPORT_KEY private in
.env. The first authorised run must be test-only. Before enabling, check that
no queued event has test=false. The test flag is saved when an event is created.
Changing the environment does not relabel existing events.

After test acceptance and before production, schedule the admin command
`/seasonreset Season-1` once, after confirming the season transition with staff.
This archives the current season and resets seasonal stats while keeping MMR.
Arrange persistent 24/7 hosting before production. For production only, allowlist
approved guild ID and channel ID pairs in RLESPORT_LIVE_SOURCES, for example
123:456,123:789. Include production queues and the submission channel. A rename
reported in a queue uses that queue. Unlisted sources and imports default to test.
Only set RLESPORT_ENABLED=1 and restart after explicit authorisation.

## Webhook contract

POST https://www.rlesport.gg/hooks/sixmans-bot with JSON and Authorization bearer
authentication. Send an HTTP 200 response with plain text OK after durable acceptance,
including duplicate deliveries. Deduplicate by event_id. Apply changes to the
series by match_id so a distinct revert event is not discarded as a duplicate.
The receiver should upsert player links by Discord ID. Examples use abbreviated
lineups and fictitious IDs. Live matches contain all participants.

```json
{
  "type": "series", "event_id": "example-1", "match_id": "abc123",
  "guild_id": "123", "channel_id": "456", "test": true, "reverted": false,
  "season": "Season-1", "played_at": "2026-12-28T12:00:00+00:00",
  "winner_side": "orange", "forced": false, "score": null, "game_winners": null,
  "orange_team": ["111"], "blue_team": ["222"],
  "players": [
    {"discord_id":"111", "discord_name":"Example One", "rl_name":"Example", "tracker_url":"https://rocketleague.tracker.network/rocket-league/profile/epic/Example/overview", "rank":"B", "pre_mmr":1600, "post_mmr":1610, "won":true},
    {"discord_id":"222", "discord_name":"Example Two", "rl_name":"Player Two", "tracker_url":"https://rocketleague.tracker.network/rocket-league/profile/steam/76561198012345678/overview", "rank":"B", "pre_mmr":1600, "post_mmr":1590, "won":false}
  ]
}
```

```json
{"type":"series","event_id":"example-2","match_id":"abc123","guild_id":"123","test":true,"reverted":true}
```

```json
{"type":"player_link","event_id":"example-3","guild_id":"123","discord_id":"111","test":true,"tracker_url":"https://rocketleague.tracker.network/rocket-league/profile/epic/Example/overview","rl_name":"Example"}
```

The played_at value is the match start time. Each player includes their Discord
display name, falling back to the queued name. New queued series snapshot
each approved rl_name and tracker_url together. Steam URLs use 17-digit IDs.
For Epic, verify the exact current name for initial replay matching. Older
events can use cached guild members. A missing live name holds the event for
review. Only test events can use an unknown-player placeholder. Universal and
non-3v3 series are accepted but excluded from published stats by the receiver.

## Offline player links

Run `python scripts/export_verified_links.py GUILD_ID` for a count only.
With `--write` it creates a private test-only JSON array in the ignored data
directory. It never uploads or queues anything. It skips pending links and
profiles without clear guild approval history. Check the count and agree on a
transfer method before sharing. Existing files are never overwritten.

## Replay collection

After saving the result and closing the match, the bot tags the winning players
in a replay request, then posts the result without waiting for files.
Any participant can use **Upload replays** on the request in the enabled
queue channel. Upload original .replay files directly through the Discord form.
The bot accepts up to five unique files per series, each up to 20 MiB, subject
to Discord account and server limits. The name and header checks are preliminary.
They cannot verify that the file belongs to the series.

Files are private to the bot host under
`data/replays/<guild_id>/<match_id>/<uploader_id>-<sha256>.replay`.
The filename records the uploader and supports duplicate detection. No game
number is inferred. Treat these files as untrusted and include the directory
in backups. Reverting the result blocks further uploads. Existing files remain
on disk for staff review.

Enable `RLESPORT_REPLAYS_ENABLED=1` only after the one-file test is cleared.
With results enabled this scans **all existing eligible files** every minute.
Keep live sources empty during testing. Each original is posted separately
to `https://www.rlesport.gg/hooks/sixmans-replay` with the result bearer key,
the archived test flag, series, guild, uploader, byte length and SHA-256.
Only HTTP 200 with plain OK removes the bytes. A .sent receipt preserves
the slot and prevents duplicate submissions. HTTP 400 quarantines the file
as .alert pending a private Tracker staff notification, then .held. Invalid
local files use .invalid pending notification. Other failures including 409
keep the file for retry. Pending reversals and reverted series are skipped.
Ask for every game including losses. Keep daily backups off Railway.
Scores and game_winners stay null.

## Recovery and checks

A finished series and its event commit together. The JSON buffer is disposable
after migration. Reverts retain the original archive row, hide it from active
statistics and enqueue a correction with its original test flag. A crash during
profile restoration is recovered on startup. Tracker approval stages the event
before saving the player and reconciles interrupted saves on restart.

One worker sends the oldest eligible event first. HTTP 400 holds the original
payload with its reason. Other events continue. A separate worker retries alerts
every 30 seconds in that server's private Tracker review channel. Configure it
with `/setup trackerchannels`. Messages remain held after notification for manual
review. Other HTTP failures, timeouts and unexpected bodies retry with delays
from 2 seconds to 5 minutes. Use a read-only connection for these checks.

```sql
SELECT reverted, count(*) FROM series_archive GROUP BY reverted;
SELECT count(*) AS live_pending FROM rlesport_outbox WHERE json_extract(payload,'$.test')=0;
SELECT event_id, staged FROM rlesport_outbox WHERE staged LIKE 'alert:%' OR staged LIKE 'rejected:%';
SELECT count(*) FROM series_revert_pending;
```
