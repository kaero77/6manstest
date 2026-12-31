# Rocket League 6-Man Scrim Bot

Discord bot for organizing 6-man (3v3) scrims with a custom rank system (Universal, D–A, S, X), per-channel queues, one-time rank checks, and promotion tracking.

## Rank System

| Rank | MMR Range |
|------|-----------|
| **S** | 2000+ MMR; RLCS: consistent Top 8 or one Top 4 |
| **X** | 1850–1999 MMR; RLCS: consistent Top 12 or one Top 8 |
| **A** | 1750–1849 MMR; RLCS: consistent Top 17 or one Top 12 |
| **B** | 1550–1749 MMR; RLCS: consistent Top 32 or one Top 17 |
| **C** | 1300–1549 MMR |
| **D** | 0–1299 MMR |
| **Universal** | Open queue for every rank; starts at 0 MMR and can go below zero |

The Universal queue is open to players of every rank, including unranked players. Its rating starts at 0, can go negative, and is separate from every rank-specific rating. A player can join their assigned-rank queue or the queue one tier below; a match changes only the rating for the queue they played in. Their assigned rank and other queue ratings stay unchanged. For example, an A player in a B queue earns or loses B-queue MMR, while their A MMR is untouched. Old Rank E profiles move to D with their earned MMR and historical statistics intact.

For RLCS placements, “consistent” means meeting the placement in 3 of 6 events in the season. Subs, managers, and coaches do not count. These are the current placement rules and may be revised by staff in a future season.
Use `/rules` in Discord to post the full rules embed.

## Queue and Channel Scope

Channels start disabled. A member with **Manage Server** can run `/setup queuepanel` in each server text channel that needs a queue. Use `/setup scrimchannel` to enable commands without posting a panel. Existing saved channels stay enabled across restarts. Use `/setup list` to check them. Each enabled channel has an independent queue. A player cannot join more than one queue. Match controls work in the private room for their match, and staff can use `/forceend` and `/fixscrimaccess` there. The allowed queue roster is saved in the existing SQLite QueueManager store and restored after restart when valid. An interrupted live match is cancelled after restart; it is not resumed mid-series, tracked temporary channels are cleaned up, and no MMR is awarded for the interrupted match.

## Queue Panel (Buttons)

Run `/setup queuepanel` in each intended queue channel to post a persistent **Join Queue** / **Leave Queue** panel. It shows capacity, player rank and MMR, and relative wait time. Waiting entries expire after one hour, including after a restart; players receive a DM if their server settings allow it. Join and leave confirmations are private. The panel message ID and waiting roster use the existing SQLite QueueManager store and recover after restart.

Player-facing embeds use a shared SSA 6 Mans visual header, section labels, palette, and footer. Match, team selection, profile, and staff cards keep their next action and key stats near the top. The leaderboard uses circular player avatars, a highlighted top three, and aligned MMR and record columns.

## Match Flow

1. **6 players join** the queue (button or `/join`)
2. The bot links a private match room in the queue. Players and staff can see the room. The lobby card updates as players join or leave lobby voice and shows a Discord countdown to timeout.
3. Players have 60 seconds to choose a method. A majority ends the vote early. Without one, teams are randomized. Players vote for **Balanced**, **Team Captains**, **Randomise**, or **Choose Teams**. Balanced mode minimizes team MMR difference among valid splits; it does not promise a maximum gap. Draft and self-pick modes are not MMR-balanced.
4. The bot creates temporary orange and blue voice channels.
5. Orange creates the private match and Blue joins. After the best of five, vote once for the series winner. Four matching votes confirm the result. Players can change their ballot until then.
6. The bot posts the series winner and recorded score in the queue channel and applies MMR once, after the series is confirmed. MMR changes by **7–13** based on team-average MMR difference.
7. Temporary text and voice channels are deleted during normal completion and cancellation. If the process restarts mid-match, the bot cancels the match and retries cleanup for tracked channels; the series does not resume.

## Commands

### Players
| Command | Description |
|---------|-------------|
| `/commands` | List all bot commands |
| `/help` | Open a private, topic-by-topic quick-start guide |
| `/rules` | Show rank rules |
| `/rank` | Your assigned rank and its MMR |
| `/profile [player]` | Current and peak MMR, career and seasonal stats |
| `/leaderboard` | Leaderboard for the selected rank or queue rating |
| `/season [season]` | Active or archived seasonal standings and recorded awards (five-match minimum) |
| `/seasonreset <new season>` | Archive current season and start a manually named season (admin) |
| `/compare @player` | Compare your profile with another player |
| `/matchhistory [player]` | Show the player's five latest recorded matches |
| `/matchups [player]` | Show best teammate/opponent records from saved matches with recorded lineups (three-match minimum) |
| `/achievements [player]` | Show unlocked profile achievements |
| `/matchfeedback <match_id> <category> <details>` | Privately send one feedback or issue report per category for a completed match |
| `/vote @player` | Vote on a promotion trial (three same-rank votes pass) |
| `/join` / `/leave` / `/queue` | Queue commands (buttons preferred) |

### Owner / Admin
| Command | Description |
|---------|-------------|
| `/rankcheck @player <mmr>` | One-time rank check (owner/admin only) |
| `/clearqueue` | Confirm before clearing the current queue; a changed roster cancels confirmation (admin) |
| `/forcequeueadd @player` | Staff-add a ranked player to the current queue; full queues start the normal match flow |
| `/forcequeueremove @player` | Staff-remove a player; queued party members leave with them |
| `/forcestart` | Start match with current players |
| `/forceend` | Confirm before canceling a scrim or forcing an Orange/Blue result |
| `/revertmatch` | Revert an already recorded match result (staff only; provide a reason) |
| `/matchaudit` | View recorded staff actions for a match |
| `/fixscrimaccess` | Fix players who can't see scrim channels |
| `/setrank @player` | Set rank manually |
| `/removerank @player <rank>` | Choose and remove one rank role; other ranks and queue MMR are kept |
| `/assignrlcs @player <S/X/A/B>` | Assign a verified RLCS placement rank |
| `/resetrankcheck @player` | Allow re-rank-check |
| `/granttrial @player` | Grant trial for next rank |
| `/staffoverview` | Private live queue, active match, recent result, and unresolved-result dashboard (admin) |
| `/queueanalytics` | Private wait-time and match-start analytics from retained results (admin) |
| `/feedbackreview [report_id]` | Privately list open reports or mark one reviewed in the audit log (admin) |
| `/reliability @player` | Review observed lobby declines and missed voice deadlines (admin) |
| `/setup queuepanel` | Post join/leave button panel |
| `/setup validate` | Check required bot permissions, role hierarchy, channel, and intents |
| `/setup scrimcategory` | Category for temporary match channels |
| `/setup rankrole` | Link a rank to a Discord role |
| `/setup scrimchannel` | Enable commands in this channel without posting a panel |
| `/setup pingbutton` | Configure the ping role and cooldown |
| `/setup list` | Show guild configuration |
| `/setup ranks set` | Configure MMR rank-role tiers |
| `/setup queuerank [rank]` | Manage Server. Run in the dedicated channel. Choose S, X, A, B, C, D or Universal. Omit the rank to check or select Clear to unlink. This works before activation, leaves NeatQueue alone and does not import its results. |
| `/setup channel_rank set` | Restrict a channel to a rank role |
| `/setup channel_rank remove` | Remove a channel rank restriction |

Both `/setup pingbutton` and `/setup_ping_button` are registered by the loaded cogs. Owner-only commands include `/shutdown_bot` and `/sync_commands`.

The ping cooldown is process-local and resets when the bot restarts. It is a best-effort anti-spam interval, not durable enforcement.

Staff actions that force or revert a result, freeze a disputed result, or edit a queue record the actor, reason, action, and timestamp in the existing SQLite QueueManager store. `/matchaudit` displays a match audit; pass `queue-<channel_id>` to view a queue's add/remove audit. Queue roster changes and their audit records are saved together. Force-add still requires an existing player rank and respects active-match, duplicate, and capacity rules. Queue commands must be run in an enabled queue channel.

## Matchmaking scope currently in code

The current implementation fills the queue for a configured channel. It does not search across queues or apply region, playlist, or MMR-range filters. Players join individually. Existing queued parties stay together. Balanced mode chooses the smallest MMR difference among party-preserving splits; captain draft and player-picked teams can be less balanced. Expanding this scope needs product-owner agreement and match-flow tests.

## Leaderboard implementation

`bot.py` loads the text and interactive leaderboard in top-level `leaderboard.py`. `cogs/leaderboard_cog.py` contains a separate visual implementation but is not loaded by the bot; treat it as an unused legacy alternative unless a future change explicitly switches the active import.

## Promotion Flow

1. Play 6-mans — winner voting updates stats automatically
2. Earn trial eligibility with **7+ games and a top-3 rank leaderboard position**, OR **+10 net games**
3. An admin starts the trial with `/granttrial`; three other players in the same rank use `/vote @player` to approve it
4. RLCS ranks (S/X) are assigned manually by admins via `/assignrlcs`

Player profile data, including peak and career records, is stored in the existing player store. Rank-local record/streak resets remain on rank changes; career totals persist. Seasons are manually managed: `/seasonreset <new season>` archives the current totals and resets seasonal stats for all saved players while preserving career stats and MMR. Automatic quarter changes do not reset the active season. Season keys can use labels such as `Season-2` or the existing `2027-Q1` format; archived keys cannot be reused. `/season` shows active standings or archived summaries and award leaders from saved season stats; standings and awards require five matches. Existing player JSON data is kept, and the active season key is saved in backward-compatible metadata. The match history store archives every series in the shared SQLite database and caches the latest ten active series in JSON. Private match feedback and observed lobby reliability events use additive tables in the existing SQLite QueueManager database; startup creates them without removing or rewriting existing tables.

Achievements are derived from player records: first/10/50 wins, 100 career games, a five-win streak, 1800 peak MMR, S/X classification, and 80% success with/against a player across at least five recorded matches with saved lineups.

## Setup

1. Create a bot at [Discord Developer Portal](https://discord.com/developers/applications)
2. Enable **Server Members Intent**. The bot requests voice-state updates for lobby ready checks.
3. Invite with `bot` + `applications.commands` scopes
4. Grant **Manage Channels** and **Move Members** for private match and voice setup. Grant **Manage Roles** if using rank role assignment.

```powershell
cd rocket-league-scrim-bot
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# Edit .env with DISCORD_TOKEN and GUILD_ID
python bot.py
```

### First-time server setup

1. Create Discord roles: `Universal`, `Rank D`, `Rank C`, `Rank B`, `Rank A`, `Rank X`, `Rank S`
2. With Manage Server, open each intended queue channel and run `/setup queuepanel` to post the persistent queue panel.
3. Link roles there: `/setup rankrole rank:Universal role:@Universal` (repeat for each configured rank queue).
4. Post rules: `/rules`
5. In that same channel, run `/setup validate` as a server member with **Manage Server**. The bot must be online and its guild commands synced. The result is visible only to you; apply any listed fixes and run it again.

`/setup validate` is read-only. It checks the current text channel and channel permissions, server permissions for channel creation and moving members, requested gateway intents, and linked rank-role availability/hierarchy. It cannot change Discord permissions or verify that an external host is healthy.

## Configuration

| Variable | Description |
|----------|-------------|
| `DISCORD_TOKEN` | Bot token |
| `GUILD_ID` | Optional legacy data-migration server ID; current slash commands sync to joined guilds |
| `QUEUE_SIZE` | Players per match (default 6) |
| `BOT_CHANNEL_ID` | Optional sync warning destination. Must also be enabled through setup. |

Run `/setup removescrimchannel` in a channel to disable it and clear its waiting queue. Finish any active matches there first. Removing the last channel disables all ordinary commands until staff enable a channel again. No restart is required for these commands.

Numeric settings are validated at startup. Invalid `QUEUE_SIZE`, `BOT_CHANNEL_ID`, or `GUILD_ID` values stop startup with the setting name and expected format. Leave `GUILD_ID` blank when no legacy data migration is needed.

## Troubleshooting

- **The bot does not start:** Check that `DISCORD_TOKEN` is set and numeric settings contain whole numbers. Keep `.env` beside `bot.py` and check the host logs for the exact validation message.
- **Slash commands are missing:** Confirm the bot is online in the server, then check startup logs for guild command sync errors. The bot retries a failed sync after reconnecting.
- **`/setup validate` reports a problem:** Run it in the enabled queue channel as a server member with Manage Server, apply each listed Discord permission or role fix, then run it again.
- **The channel is disabled.** A member with Manage Server can run `/setup queuepanel` there.
- **A queue panel is missing or outdated:** Use `/setup queuepanel` to recreate it, then check the bot has View Channel, Send Messages, Embed Links, and Read Message History in that channel.

## Operations and backups

See [DEPLOYMENT.md](DEPLOYMENT.md) for hosting expectations and backup/restore commands. The v1 matchmaking and series rules are implemented; host selection, live server permissions, command sync, and restore behavior still need deployment verification.

Guild config (roles, channels) is stored in `data/guild.json`. Player data in `data/players.json`.

## Staff access

An administrator or owner can run `/setup staffrole role:@Staff` with a dedicated
Discord role. Assign that role to trusted moderators in Discord. It cannot be a
bot-managed role, @everyone, or a role automatically assigned by the rank system.

- Read, see history and send messages in enabled queue channels and the Tracker review channel.
- View and join 6 Mans lobby and team voice channels, including new ones.
- Verify other players using the review button or `/verifytracker`. Enter current ranked
  2v2 MMR manually after checking ownership, name and the rating history for boosting.

This grants no server administration, member movement or general role management.
The bot needs Manage Roles and permission to edit the target channel overwrites.
Individual member denials can still block access. Use `/setup list` to see the role.
Repeat the command to retry failed permission changes or replace the role.
When Discord deletes a queue channel, the bot removes its saved settings,
panel and waiting roster. On startup and during `/setup staffrole`, it checks
missing queues with Discord. Only an Unknown Channel response triggers
cleanup. Access errors and temporary outages leave the queue configured.

Use `/setup staffrole clear:True` to stop delegation and restore the permission bits
the bot changed. If Discord rejects cleanup, fix permissions and retry clearing.

## Rocket League Tracker

With Manage Server, run `/setup trackerchannels players:#link-tracker staff:#tracker-review`.
Choose two different permanent text channels. The bot needs View Channel and Send Messages
in both, plus Embed Links in staff review. Hide the review channel from @everyone and check that only staff roles and the
bot have access. Do not enable a queue there. Neither channel needs a queue panel.

Once configured, only the player channel accepts submissions. The staff channel receives
the Discord player, submitted URL and review instructions, including reported name changes.
The owner, administrators and designated staff can use `/verifytracker` there. Use the newest
submission. A failed alert leaves the link pending and the player can retry. Run
`/setup trackerchannels` without options to restore the default enabled-channel behavior.

Before joining, submit your Rocket League Tracker profile with `/linktracker` in the
submission channel and wait for staff approval. This applies to ranked players,
staff additions and queues restored after a restart. Steam links require the
17-digit Steam ID. Resubmit any old custom Steam URL with that ID instead.
Epic players should provide their exact current in-game name to staff and
report changes before playing. The bot sends the approved link and name
with each series to rlesport for replay matching.
Submitting pauses queue access until staff review. You can correct a pending URL by resubmitting.
The link appears on `/profile` for other players to see.
For the public `!rankcheck <URL>` alias, enable Message Content Intent in the Discord
developer portal, set `ENABLE_PREFIX_RANKCHECK=1` in .env and restart.

A reviewer other than the player clicks **Open Tracker**, checks ownership and the
current Rocket League name, then clicks **Review & approve**. Confirm or correct
the name and enter the current ranked 2v2 MMR. Epic profile URLs suggest a name,
which staff must check. Submitting approves the player. Only the newest request
works, even after restarts. For older messages or missing buttons use
`/verifytracker player link name doubles_mmr` with the link from `/profile`. A URL
alone proves neither ownership nor rating.

Use `/setup trackercooldown minutes:1440` for a day or choose 0 to disable (default).
The current setting applies to the last approval in this server. Pending corrections
do not restart the timer. A name change reported during the wait pauses queuing.
Submit the current link after expiry to notify staff.
First verification places unranked players using the configured rank thresholds;
ratings below 1100 also start in D. Reverification preserves competitive
progress. The displayed rating is a snapshot.

Linked players confirm their Rocket League name on the first join at least 14 days after verification or their last confirmation. Choose **Name changed**
to pause joining and request another review, then use `/linktracker` if the URL changed.
Discord renames have no effect. The bot cannot detect unreported changes or automatically
fetch live ratings. Duplicate checks cover matching profile URLs, not alternate accounts.

## Optional replay uploads

Orange creates the private match. After the series the winning team is responsible
for replays. Any participant can help by selecting **Upload replays** in the
queue message tagging the winners just before the confirmed result.
Upload up to five original .replay files in Discord. The bot
[stores them by series](RLESPORT.md#replay-collection). Include every game,
even losses. When delivery is enabled, acknowledged files are removed.

## Series archive and rlesport.gg

See [setup and delivery contract](RLESPORT.md). SQLite retains the full history and the JSON buffer keeps ten recent series. External delivery is disabled by default.
