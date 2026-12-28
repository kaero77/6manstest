# rlesport.gg series delivery

## Activation

The archive and outgoing queue run even when delivery is off. Stop the previous bot
and back up the whole data directory before upgrading. Keep the SQLite database,
players file, pending journal and JSON buffer together when restoring a backup.
The first startup imports existing results into data/queue_manager.db before
refreshing data/match_history.json with the latest ten active series. Import is
repeatable. Previously pruned records cannot be reconstructed.

Set these values in the bot's local .env. Keep the key private.

- RLESPORT_LIVE_SOURCES is a comma-separated list of approved guild ID and channel
  ID pairs, for example 123:456,123:789. Include production queue channels and
  the player submission channel. A name change reported in a queue uses that queue.
  All other sources, legacy results and unknown origins default to test. Set this
  before the first real series. Changing settings does not relabel queued events.
- RLESPORT_ENABLED defaults to 0. Leave it off until Ryan confirms the proposed
  fields, test isolation and acknowledgment format. Test events are delivered
  with test=true once enabled. The receiver must keep them out of public records.
- RLESPORT_KEY is the private bearer key. Set RLESPORT_ENABLED=1 and restart
  after the endpoint is ready. No webhook URL override or redirects are used.

## Proposed contract for Ryan

POST https://www.rlesport.gg/hooks/sixmans-bot with JSON and Authorization bearer
authentication. Send a 2xx response with plain text OK after durable acceptance,
including duplicate deliveries. Deduplicate by event_id. Apply changes to the
series by match_id so a distinct revert event is not discarded as a duplicate.
The receiver should upsert player links by Discord ID. Examples use abbreviated
lineups and fictitious IDs. Live matches contain all participants.

```json
{
  "type": "series", "event_id": "example-1", "match_id": "abc123",
  "guild_id": "123", "channel_id": "456", "test": true, "reverted": false,
  "season": "2026-Q4", "played_at": "2026-12-28T12:00:00+00:00",
  "winner_side": "orange", "forced": false, "score": null, "game_winners": null,
  "orange_team": ["111"], "blue_team": ["222"],
  "players": [
    {"discord_id":"111", "rank":"B", "pre_mmr":1600, "post_mmr":1610, "won":true},
    {"discord_id":"222", "rank":"B", "pre_mmr":1600, "post_mmr":1590, "won":false}
  ]
}
```

```json
{"type":"series","event_id":"example-2","match_id":"abc123","guild_id":"123","test":true,"reverted":true}
```

```json
{"type":"player_link","event_id":"example-3","guild_id":"123","discord_id":"111","test":true,"tracker_url":"https://rocketleague.tracker.network/rocket-league/profile/epic/Example/overview","rl_name":"Example"}
```

The played_at value is the existing match start time. Older records can have
missing fields, including season. New Tracker approvals trigger events. Existing
verified profiles are not automatically exported. Replay uploads await a separate
file contract.

## Recovery and checks

A finished series and its event commit together. The JSON buffer is disposable
after migration. Reverts retain the original archive row, hide it from active
statistics and enqueue a correction with its original test flag. A crash during
profile restoration is recovered on startup. Tracker approval stages the event
before saving the player and reconciles interrupted saves on restart.

One worker sends the oldest event first. Timeouts, network failures, HTTP errors
and unexpected bodies retain it. Retry delay doubles from 2 seconds to 5 minutes.
A permanently rejected item blocks later events. Check the key, receiver and
logs, then restart after correcting configuration. Never delete pending rows
to bypass errors. Inspect counts on a read-only connection with these queries.

```sql
SELECT reverted, count(*) FROM series_archive GROUP BY reverted;
SELECT staged, count(*) FROM rlesport_outbox GROUP BY staged;
SELECT count(*) FROM series_revert_pending;
```
