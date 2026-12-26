# Rocket League 6-Man Scrim Bot

Discord bot for organizing 6-man (3v3) scrims with a custom rank system (A–E, S, X), per-channel queues, one-time rank checks, and promotion tracking.

## Rank System

| Rank | MMR Range |
|------|-----------|
| **A** | 1800+ |
| **B** | 1600–1799 |
| **C** | 1400–1599 |
| **D** | 1200–1399 |
| **E** | Below 1200 |
| **S** | RLCS — Consistent Top 8 or 1 Top 4 |
| **X** | RLCS — Consistent Top 12 or 1 Top 8 |

Use `/rules` in Discord to post the full rules embed.

## Multi-Channel Support

Each text channel runs its **own independent queue**. Multiple 6-mans can happen at the same time in different channels. A player can only be in **one queue at a time** across the server.

## Queue Panel (Buttons)

Run `/setup queuepanel` in a scrim channel to post a persistent **Join Queue** / **Leave Queue** button panel.

## Match Flow

1. **6 players join** the queue (button or `/join`)
2. Players pick team formation: **Randomise**, **Team Captains**, or **Choose Teams**
3. Bot creates temporary channels:
   - `scrim-XXXXXX-chat` (text)
   - `scrim-XXXXXX-orange` (voice)
   - `scrim-XXXXXX-blue` (voice)
4. After the match, players vote **Orange Won** / **Blue Won** in the scrim chat
5. **4 votes** on one team confirms the result → MMR changes by **7–13** based on team strength
6. Temporary channels are deleted automatically

## Commands

### Players
| Command | Description |
|---------|-------------|
| `/commands` | List all bot commands |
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
| `/fixscrimaccess` | Fix players who can't see scrim channels |
| `/setrank @player` | Set rank manually |
| `/assignrlcs @player <S/X>` | Assign S or X competitive classification |
| `/resetrankcheck @player` | Allow re-rank-check |
| `/granttrial @player` | Grant trial for next rank |
| `/setup queuepanel` | Post join/leave button panel |
| `/setup scrimcategory` | Category for temp scrim channels |
| `/setup rankrole` | Link @Rank A/B/C… to Discord role |
| `/setup scrimchannel` | Enable 6-mans in this channel |
| `/setup list` | Show configuration |

## Promotion Flow

1. Play 6-mans — winner voting updates stats automatically
2. Earn trial eligibility with **7+ games and a top-3 rank leaderboard position**, OR **+10 net games**
3. An admin starts the trial with `/granttrial`; three other players in the same rank use `/vote @player` to approve it
4. RLCS ranks (S/X) are assigned manually by admins via `/assignrlcs`

Player profile data, including peak and career records, is stored in the existing player store. Rank-local record/streak resets remain on rank changes; career totals persist. Seasonal leaderboard stats use UTC calendar quarters. Match history remains in the existing match history store, which retains the latest 50 results.

Achievements are derived from player records: first/10/50 wins, 100 career games, a five-win streak, 1800 peak MMR, and S/X classification.

## Setup

1. Create a bot at [Discord Developer Portal](https://discord.com/developers/applications)
2. Enable **Server Members Intent**
3. Invite with `bot` + `applications.commands` scopes
4. Grant **Manage Roles** if using rank role assignment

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
2. In each scrim channel: `/setup scrimchannel`
3. Link roles: `/setup rankrole rank:A role:@Rank A` (repeat for each)
4. Post rules: `/rules`

## Configuration

| Variable | Description |
|----------|-------------|
| `DISCORD_TOKEN` | Bot token |
| `GUILD_ID` | Server ID (slash commands sync here) |
| `QUEUE_SIZE` | Players per match (default 6) |
| `BOT_CHANNEL_ID` | Only channel where bot commands and public messages are allowed (default `1513937364106477650`) |

The bot is restricted to the configured `BOT_CHANNEL_ID`. Slash commands and persistent buttons used elsewhere are rejected, queue panels in other channels are not restored, and match chat stays in the allowed channel. Match voice channels can still be created and managed.

Guild config (roles, channels) is stored in `data/guild.json`. Player data in `data/players.json`.
