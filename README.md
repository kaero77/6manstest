# Rocket League 6-Man Scrim Bot

Discord bot for organizing 6-man (3v3) scrims with a custom rank system (A–E, S, X), per-channel queues, one-time rank checks, and promotion tracking.

## Rank System

| Rank | MMR Range |
|------|-----------|
| **A** | 1700–1800+ |
| **B** | 1500–1699 |
| **C** | 1300–1499 |
| **D** | 1100–1299 |
| **E** | Below 1099 |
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
5. **4 votes** on one team confirms the result → winners **+10 MMR**, losers **-10 MMR**
6. Temporary channels are deleted automatically

## Commands

### Players
| Command | Description |
|---------|-------------|
| `/commands` | List all bot commands |
| `/rules` | Show rank rules |
| `/rank` | Your rank, scrim MMR, promotion status |
| `/leaderboard` | Leaderboard for your rank tier |
| `/vote @player` | Vote to promote someone on trial |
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
| `/assignrlcs @player` | Assign S or X rank |
| `/resetrankcheck @player` | Allow re-rank-check |
| `/granttrial @player` | Grant trial for next rank |
| `/setup queuepanel` | Post join/leave button panel |
| `/setup scrimcategory` | Category for temp scrim channels |
| `/setup rankrole` | Link @Rank A/B/C… to Discord role |
| `/setup scrimchannel` | Enable 6-mans in this channel |
| `/setup list` | Show configuration |

## Promotion Flow

1. Play 6-mans — winner voting updates stats automatically
2. Earn trial when: **7+ games + top 3** on your rank leaderboard, OR **+10 net games**
3. Other players in your rank use `/vote @player` to confirm promotion
4. RLCS ranks (S/X) are assigned manually by admins via `/assignrlcs`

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

Guild config (roles, channels) is stored in `data/guild.json`. Player data in `data/players.json`.
