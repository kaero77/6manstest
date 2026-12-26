# Interrupted match results

Run one bot process per shared data directory. Keep the whole data directory on persistent storage. Back up players.json, match_history.json and match_history.pending.json together while the bot is stopped.

Before changing player records, the bot saves a lock with the roster and pre-match snapshots. The final history entry is written after all player updates. When the bot starts, players in unresolved results cannot join solo or in parties. Other players can still queue.

## Staff recovery

1. Fix storage errors first. Back up the data directory. Avoid manual profile edits for locked players.
2. As a server administrator, run /recoverresult in a permanent channel to list locked matches for this server. Supply match_id alone to inspect the roster, winner and available action.
3. Check the reported winner, match history and affected profiles. If history exists and all awards are correct, select Keep. This releases the lock without awarding another game.
4. If no final history exists, select Void to restore all pre-match snapshots. This overwrites later manual profile changes. If profiles have been edited or the evidence conflicts, stop and coordinate with the project lead before proceeding.
5. Confirm the ID is absent from /recoverresult and check player profiles, roles and temporary channel cleanup. Retry after repairing storage if the lock remains.

The journal covers interrupted result application. It does not restore normal queues or running matches, protect a separate staff reversal from process termination, or make the underlying player file crash-proof. If a file cannot be read, restore a consistent backup before restarting. Never erase the journal to bypass a lock.
