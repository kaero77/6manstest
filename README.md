# Rocket League 6-Man Scrim Bot

Discord bot for organizing 6-man (3v3) scrims with a custom rank system (A–E, S, X), per-channel queues, one-time rank checks, and promotion tracking.

## Rank System

| Rank | MMR Range |
|------|-----------|
| **S** | RLCS — Consistent Top 8 or 1 Top 4 |
| **X** | RLCS — Consistent Top 12 or 1 Top 8 |
| **A** | 1800+ |
| **B** | 1600–1799 |
| **C** | 1400–1599 |
| **D** | 1200–1399 |
| **E** | Below 1200 |


Use `/rules` in Discord to post the full rules embed.

## Queue and Channel Scope

Channels start disabled. A member with **Manage Server** can run `/setup queuepanel` in each server text channel that needs a queue. Use `/setup scrimchannel` to enable commands without posting a panel. Existing saved channels stay enabled across restarts. Use `/setup list` to check them. Each enabled channel has an independent queue. A player cannot join more than one queue. Match controls work in the private room for their match, and staff can use `/forceend` and `/fixscrimaccess` there. The allowed queue roster is saved in the existing SQLite QueueManager store and restored after restart when valid. An interrupted live match is cancelled after restart; it is not resumed mid-series, tracked temporary channels are cleaned up, and no MMR is awarded for the interrupted match.

## Queue Panel (Buttons)

Run `/setup queuepanel` in each intended queue channel to post a persistent **Join Queue** / **Leave Queue** / **My Queue Status** panel. The panel shows slots filled out of six, each player's rank and MMR, and a live relative join time. **My Queue Status** privately shows your queue position and wait. Joining and leaving gives private confirmation; routine joins no longer add a public chat message. The panel message ID and waiting queue roster are stored in the existing SQLite QueueManager database and restored after restart.

Player-facing embeds use a shared SSA 6 Mans visual header, section labels, palette, and footer. Match, team selection, profile, and staff cards keep their next action and key stats near the top. The leaderboard uses circular player avatars, a highlighted top three, and aligned MMR and record columns.

## Match Flow

1. **6 players join** the queue (button or `/join`)
2. The bot links a private match room in the queue. Players and staff can see the room. The lobby card updates as players join or leave lobby voice and shows a Discord countdown to timeout.
3. Players have 60 seconds to choose a method. A majority ends the vote early. Without one, teams are randomized. Players vote for **Balanced**, **Team Captains**, **Randomise**, or **Choose Teams**. Balanced mode minimizes team MMR difference among valid splits; it does not promise a maximum gap. Draft and self-pick modes are not MMR-balanced.
4. The bot creates temporary orange and blue voice channels.
5. After the series, players vote for the overall winner in the private room. Each player has one ballot and can change it until the result is confirmed. Four of six players must agree.
6. The bot posts the series winner in the queue channel and applies MMR once. MMR changes by **7–13** based on team-average MMR difference.
7. Temporary text and voice channels are deleted during normal completion and cancellation. If the process restarts mid-match, the bot cancels the match and retries cleanup for tracked channels; the series does not resume.

## Commands

### Players
| Command | Description |
|---------|-------------|
| `/commands` | List all bot commands |
| `/help` | Open a private, topic-by-topic quick-start guide |
| `/rules` | Show rank rules |
| `/rank` | Your rank, scrim MMR, promotion status |
| `/profile [player]` | Current and peak MMR, career and seasonal stats |
| `/leaderboard` | Leaderboard for your rank tier |
| `/compare @player` | Compare your profile with another player |
| `/matchhistory [player]` | Show the player's five latest recorded matches |
| `/achievements [player]` | Show unlocked profile achievements |
| `/vote @player` | Vote on a promotion trial (three same-rank votes pass) |
| `/join` / `/leave` / `/queue` | Queue commands (buttons preferred) |

### Owner / Admin
| Command | Description |
|---------|-------------|
| `/rankcheck @player <mmr>` | One-time rank check (owner/admin only) |
| `/clearqueue` | Clear this channel's queue |
| `/forcestart` | Start match with current players |
| `/forceend` | Cancel scrim or force Orange/Blue win |
| `/revertmatch` | Revert an already recorded match result (staff only; provide a reason) |
| `/matchaudit` | View recorded staff actions for a match |
| `/fixscrimaccess` | Fix players who can't see scrim channels |
| `/setrank @player` | Set rank manually |
| `/assignrlcs @player <S/X>` | Assign S or X competitive classification |
| `/resetrankcheck @player` | Allow re-rank-check |
| `/granttrial @player` | Grant trial for next rank |
| `/setup queuepanel` | Post join/leave button panel |
| `/setup validate` | Check required bot permissions, role hierarchy, channel, and intents |
| `/setup scrimcategory` | Category for temporary match channels |
| `/setup rankrole` | Link a rank to a Discord role |
| `/setup scrimchannel` | Enable commands in this channel without posting a panel |
| `/setup pingbutton` | Configure the ping role and cooldown |
| `/setup list` | Show guild configuration |
| `/setup ranks set` | Configure MMR rank-role tiers |
| `/setup channel_rank set` | Restrict a channel to a rank role |
| `/setup channel_rank remove` | Remove a channel rank restriction |

Both `/setup pingbutton` and `/setup_ping_button` are registered by the loaded cogs. Owner-only commands include `/shutdown_bot` and `/sync_commands`.

The ping cooldown is process-local and resets when the bot restarts. It is a best-effort anti-spam interval, not durable enforcement.

Staff actions that force or revert a result, or freeze a disputed result, record the actor, reason, action, and timestamp in the existing SQLite QueueManager store. `/matchaudit` displays the recent audit trail for a match.

## Matchmaking scope currently in code

The current implementation fills the queue for a configured channel. It does not search across queues or apply region, playlist, or MMR-range filters. Players join individually. Existing queued parties stay together. Balanced mode chooses the smallest MMR difference among party-preserving splits; captain draft and player-picked teams can be less balanced. Expanding this scope needs product-owner agreement and match-flow tests.

## Leaderboard implementation

`bot.py` loads the text and interactive leaderboard in top-level `leaderboard.py`. `cogs/leaderboard_cog.py` contains a separate visual implementation but is not loaded by the bot; treat it as an unused legacy alternative unless a future change explicitly switches the active import.

## Promotion Flow

1. Play 6-mans — winner voting updates stats automatically
2. Earn trial eligibility with **7+ games and a top-3 rank leaderboard position**, OR **+10 net games**
3. An admin starts the trial with `/granttrial`; three other players in the same rank use `/vote @player` to approve it
4. RLCS ranks (S/X) are assigned manually by admins via `/assignrlcs`

Player profile data, including peak and career records, is stored in the existing player store. Rank-local record/streak resets remain on rank changes; career totals persist. Seasonal leaderboard stats use UTC calendar quarters. Match history remains in the existing match history store, which retains the latest 50 results.

Achievements are derived from player records: first/10/50 wins, 100 career games, a five-win streak, 1800 peak MMR, and S/X classification.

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

1. Create Discord roles: `Rank A`, `Rank B`, `Rank C`, `Rank D`, `Rank E`, `Rank S`, `Rank X`
2. With Manage Server, open each intended queue channel and run `/setup queuepanel` to post the persistent queue panel.
3. Link roles there: `/setup rankrole rank:A role:@Rank A` (repeat for each rank).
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

## Rocket League Tracker

In an enabled channel use `/linktracker` with your Rocket League Tracker profile URL.
Submitting pauses queue access until staff review. You can correct a pending URL by resubmitting.
The link appears on `/profile` for other players to see. Linking is optional.
For the public `!rankcheck <URL>` alias, enable Message Content Intent in the Discord
developer portal, set `ENABLE_PREFIX_RANKCHECK=1` in .env and restart.

An admin other than the player must check ownership independently, open the pending
link in `/profile`, and run `/verifytracker player link name doubles_mmr` with the
current ranked 2v2 rating. A URL alone proves neither ownership nor rating.
First verification places unranked or newly registered E players using the existing
thresholds. Reverification preserves competitive progress. The displayed rating is a snapshot.

Linked players confirm their Rocket League name when joining. Choose **Name changed**
to pause joining and request another review, then use `/linktracker` if the URL changed.
Discord renames have no effect. The bot cannot detect unreported changes or automatically
fetch live ratings. Duplicate checks cover matching profile URLs, not alternate accounts.
