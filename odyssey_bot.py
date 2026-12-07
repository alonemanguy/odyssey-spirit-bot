import asyncio
import json
import os
import random
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

from odyssey_data import (
    ACHIEVEMENTS,
    EXPLORE_LOCATIONS,
    FISH,
    OCEAN_EVENTS,
    PETS,
    QUESTS,
    TITLES,
    WEATHER_TYPES,
    SESSIONS,
    WEEKLY_PROMPTS,
    BUMP_BOTS,
)

import odyssey_aternos
import odyssey_community
import odyssey_companion
import odyssey_growth

# ===== GUILD =====
GUILD_ID = 1345963951724171364             # Odyssey Lands

# Initialize bot with intents
intents = discord.Intents.default()
intents.message_content = True             # still needed for the ! prefix commands

# The Server Members intent is privileged: if it is switched on here but not in
# the Discord developer portal, the bot cannot log in at all. It is enabled in
# the portal, so it is on by default; set ENABLE_MEMBER_INTENT=0 to fall back to
# polling member_count, which needs no privileged intent.
if os.environ.get("ENABLE_MEMBER_INTENT", "1").strip().lower() not in {
        "0", "false", "no", "off"}:
    intents.members = True
bot = commands.Bot(command_prefix='!', intents=intents, help_command=None,
                   case_insensitive=True)

# ===== DATA =====
player_data = {}
guild_data = {}
quest_log = {}
pet_data = {}
weather_status = "Calm"

# Profiles used to live in RAM only, so every Actions run started from an empty
# world - coins, levels, pets and streaks vanished every few hours. They are now
# written to disk after each command and reloaded on boot.
STATE_FILE = os.environ.get("ODYSSEY_STATE_FILE", "state/odyssey_state.json")
state_meta = {"last_daily_prompt": None, "last_session_nudge": None}

# How long one process may run. The workflow fires every 300 minutes, so this
# has to stay below that or two copies of the bot answer the same command.
RUN_BUDGET_MINUTES = int(os.environ.get("RUN_BUDGET_MINUTES", "285"))

# ===== THE SMP =====
# Aternos has no API and its terms forbid automating the website, so the bot
# cannot press Start. Share access is the sanctioned route, and any player who
# has been granted the "Start" permission can use it.
SERVER_NAME = "Odyssey Lands SMP"
SERVER_JAVA_HOST = os.environ.get("SERVER_JAVA_HOST", "odysseyland.aternos.me")
SERVER_JAVA_PORT = int(os.environ.get("SERVER_JAVA_PORT", "56870"))
SERVER_BEDROCK_HOST = os.environ.get("SERVER_BEDROCK_HOST", "odysseyland.aternos.me")
SERVER_BEDROCK_PORT = int(os.environ.get("SERVER_BEDROCK_PORT", "19132"))
SERVER_PANEL_URL = os.environ.get("SERVER_PANEL_URL", "https://aternos.org/go/")
SERVER_DISCORD_INVITE = "https://discord.gg/fvbDtwzPWP"

# ===== ROUTINES =====
# The rhythm the bot keeps on its own: one question a day at a fixed hour, and a
# nudge an hour before each standing evening (see SESSIONS). Both land in #event-announcements
# because the bot is denied Send Messages in #general on purpose (see
# FLAVOUR_CHANNEL_ID) - a prompt aimed at #general could never have posted.
ROUTINE_CHANNEL_ID = int(os.environ.get("ROUTINE_CHANNEL_ID", "1345976335700328530"))
DAILY_PROMPT_HOUR_UTC = 15          # 18:00 UTC+3 - after school, before dinner
SESSION_NUDGE_HOUR_UTC = 16         # 19:00 UTC+3, an hour before either evening
# Which days count is SESSIONS in odyssey_data.py: 5 = Saturday, 6 = Sunday.

def load_state():
    """Read saved profiles from disk. Missing or corrupt file just means a new world."""
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        print(f"Could not read {STATE_FILE} ({exc}); starting empty")
        return

    for key, profile in (raw.get("players") or {}).items():
        try:
            user_id = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(profile, dict):
            player_data[user_id] = profile
    meta = raw.get("meta")
    if isinstance(meta, dict):
        state_meta.update(meta)
    print(f"Loaded {len(player_data)} saved profile(s) from {STATE_FILE}")


def save_state():
    """Write profiles atomically so a killed run can't leave half a JSON file."""
    folder = os.path.dirname(STATE_FILE)
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp_path = f"{STATE_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(
                {"players": {str(k): v for k, v in player_data.items()},
                 "meta": state_meta},
                handle, indent=1, sort_keys=True,
            )
        os.replace(tmp_path, STATE_FILE)
    except OSError as exc:
        print(f"Could not save {STATE_FILE}: {exc}")


def refresh_streak(player):
    """Keep the login streak current on use.

    This used to be a 24-hour tasks.loop, which never fired: each run is about
    five hours, so the streak was permanently stuck at zero.
    """
    today = datetime.now(timezone.utc).date()
    last = player.get("last_login")
    last_date = None
    if last:
        try:
            last_date = datetime.fromisoformat(str(last)).date()
        except ValueError:
            last_date = None
    if last_date == today:
        return
    if last_date and (today - last_date).days == 1:
        player["login_streak"] = player.get("login_streak", 0) + 1
    else:
        player["login_streak"] = 1
    player["last_login"] = today.isoformat()

# ===== WHERE TIDEWARDEN IS ALLOWED TO TALK =====
# The ocean/weather feed used to grab the first channel named "general" and post
# there ~150 times a day, which buried every real conversation. It now lives in
# #event-announcements. #general is for humans (and the bot is also denied Send
# Messages there, so a still-running old deployment can't spam it either).
FLAVOUR_CHANNEL_ID = int(os.environ.get("FLAVOUR_CHANNEL_ID", "1345976335700328530"))
# Once a day by default, not every two hours. Both loops read the env at import,
# so the cadence can be retuned from the workflow without touching the code.
OCEAN_EVENT_MINUTES = int(os.environ.get("OCEAN_EVENT_MINUTES", "1440"))
RANDOM_EVENT_MINUTES = int(os.environ.get("RANDOM_EVENT_MINUTES", "1440"))
LORE_ENABLED = os.environ.get("LORE_ENABLED", "1").strip().lower() not in {
    "0", "false", "no", "off"}

# ===== BUMP REMINDERS =====
# A bot account cannot run another bot's command - Discord does not deliver bot
# messages to other bots' command handlers - and DISBOARD's guidelines forbid
# auto-bumping outright. Four nudges a day in a quiet channel were ignored, so the
# reminder is now ONE ping a day at peak time to people who opted into Bump Crew.
BUMP_CHANNEL_ID = 1472965935571664969      # #📣-bump
BUMP_ROLE_ID = 1579478324088934470         # Bump Crew (self-serve in #roles)
BUMP_REMINDER_MINUTES = 30                 # tick often enough to catch the hour
BUMP_PING_HOUR_UTC = 16                    # 19:00 UTC+3, just before the evening


def flavour_channel(guild):
    """The only channel the ambient feed may post in. Never #general."""
    channel = guild.get_channel(FLAVOUR_CHANNEL_ID)
    if channel is None:
        return None
    if not channel.permissions_for(guild.me).send_messages:
        return None
    return channel

# ===== INITIALIZE PLAYER DATA =====
def get_player_data(user_id):
    """Fetch (or create) a profile, and keep the login streak honest."""
    if user_id not in player_data:
        player_data[user_id] = {
            "balance": 0,
            "inventory": [],
            "catches": 0,
            "explored": 0,
            "level": 1,
            "xp": 0,
            "xp_needed": 100,
            "achievements": [],
            "pet": None,
            "pet_level": 1,
            "guild": None,
            "titles": [],
            "active_title": None,
            "stats": {
                "total_coins_earned": 0,
                "total_fish_caught": 0,
                "total_duels": 0,
                "duel_wins": 0,
                "games_played": 0,
                "games_won": 0,
                "quests_completed": 0,
                "times_played": 0,
                "treasures_found": 0,
            },
            "daily_bonus": 0,  # Track last bonus date
            "login_streak": 0,
            "last_login": None,
            "quests": {},
            "quest_progress": {},
            "inventory_limit": 100,
        }
    player = player_data[user_id]
    refresh_streak(player)
    _ensure_quests(player)
    return player


# ===== PROGRESSION =====
# Quests and achievements used to be decoration: nothing in the codebase ever
# advanced or unlocked one. Every coin-earning command now calls record_activity,
# which advances matching quests and unlocks achievements with their reward.

def pet_bonus_for(player):
    """Pet bonus including pet-level upgrades (2% per level)."""
    base = PETS[player["pet"]]["bonus"] if player["pet"] else 1.0
    return round(base + max(0, player.get("pet_level", 1) - 1) * 0.02, 3)


def _achievement_met(player, key):
    stats = player["stats"]
    if key == "first_fish":      return stats["total_fish_caught"] >= 1
    if key == "fish_master":     return stats["total_fish_caught"] >= 100
    if key == "explorer":        return player["explored"] >= len(EXPLORE_LOCATIONS)
    if key == "millionaire":     return stats["total_coins_earned"] >= 1_000_000
    if key == "level_50":        return player["level"] >= 50
    if key == "level_100":       return player["level"] >= 100
    if key == "duelist":         return stats["duel_wins"] >= 10
    if key == "pet_lover":       return bool(player["pet"])
    if key == "quest_hero":      return stats["quests_completed"] >= 10
    if key == "streak_warrior":  return player["login_streak"] >= 7
    if key == "treasure_hunter": return stats.get("treasures_found", 0) >= 1
    if key == "harbour_master":  return player["level"] >= 25
    return False


def _unlock_achievements(player):
    unlocked = []
    for key, info in ACHIEVEMENTS.items():
        if key in player["achievements"] or not _achievement_met(player, key):
            continue
        player["achievements"].append(key)
        player["balance"] += info["reward"]
        player["stats"]["total_coins_earned"] += info["reward"]
        unlocked.append(f"🏆 **{info['name']}** +{info['reward']} coins")
    return unlocked


def _progress_quests(player, kind, amount=1):
    done = []
    for quest_id, state in (player.get("quests") or {}).items():
        if state.get("completed"):
            continue
        quest = next((q for q in QUESTS if q["id"] == quest_id), None)
        if quest is None or quest["type"] != kind:
            continue
        state["progress"] = min(quest["target"], state.get("progress", 0) + amount)
        if state["progress"] >= quest["target"]:
            state["completed"] = True
            done.append(quest["name"])
    return done


def record_activity(player, kind=None, amount=1, coins=0):
    """Advance quests and achievements; return what changed for the reply."""
    done = []
    if coins:
        done += _progress_quests(player, "coins", coins)
    if kind:
        done += _progress_quests(player, kind, amount)
    return {"quests": done, "achievements": _unlock_achievements(player)}


def add_progress(embed, result):
    """Append quest/achievement changes to a response embed."""
    lines = [f"✅ Quest ready: **{name}** — `/quest claim`"
             for name in result.get("quests", [])]
    lines += result.get("achievements", [])
    if lines:
        embed.add_field(name="Progress", value="\n".join(lines[:5]), inline=False)
    return embed


def grant_levels(player, gained):
    """A level-up is its own quest event, so it needs to be counted."""
    if gained:
        return record_activity(player, "level", gained)
    return {"quests": [], "achievements": []}


# ===== WAGERS =====
# Mini-games used to hand out coins for free. They now take a stake, so a win is
# a payout and a loss is a real loss.
DEFAULT_BET = 25
MAX_BET = 1000


def resolve_bet(player, bet):
    """Take the stake from the player. Returns the amount, or None if short."""
    try:
        amount = int(bet) if bet is not None else DEFAULT_BET
    except (TypeError, ValueError):
        return None
    amount = max(10, min(amount, MAX_BET))
    if player["balance"] < amount:
        return None
    player["balance"] -= amount
    return amount



def get_guild_data(guild_name):
    if guild_name not in guild_data:
        guild_data[guild_name] = {
            "name": guild_name,
            "created_at": datetime.now(),
            "members": [],
            "balance": 0,
            "level": 1,
            "perks": [],
        }
    return guild_data[guild_name]

# ===== EVENTS =====
def start_background_loops():
    """Start each loop exactly once.

    on_ready fires again after every reconnect, and calling .start() on a loop
    that is already running raises RuntimeError - which killed on_ready, so the
    later loops were never started at all.
    """
    for loop in (ocean_events, update_weather, random_events, bump_reminders,
                 routines, newcomer_watch, server_watch, autosave,
                 companion_ship_log):
        if not loop.is_running():
            loop.start()


@bot.event
async def on_ready():
    print(f'✨ {bot.user} has set sail on Odyssey Lands!')
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        print(f"Not a member of guild {GUILD_ID} yet - invite the bot and restart.")
    else:
        print(f"Guild: {guild.name} ({guild.id}), {guild.member_count} members")
        # A baseline for invite attribution: a join is a diff against this.
        await odyssey_growth.snapshot(guild, state_meta, save_state)
    print("Aternos start: " + ("configured" if odyssey_aternos.configured()
                               else "NOT configured (ATERNOS_SESSION/ATERNOS_SERVER)"))
    print("Member intent: " + ("on" if bot.intents.members else "off - polling instead"))
    start_background_loops()
    print("Commands ready: " + ", ".join(sorted(c.name for c in bot.commands)))


@bot.event
async def on_message(message):
    """Commands only.

    The random 8% replies, 12% reactions, 18-keyword responder and the silence
    triggers that lived here made Tidewarden talk over real conversation in
    every channel. It now speaks when it is asked something.
    """
    await bot.process_commands(message)

@tasks.loop(minutes=OCEAN_EVENT_MINUTES)
async def ocean_events():
    if not LORE_ENABLED:
        return
    for guild in bot.guilds:
        channel = flavour_channel(guild)
        if channel:
            try:
                event = random.choice(OCEAN_EVENTS)
                embed = discord.Embed(description=event, color=discord.Color.dark_teal())
                embed.set_footer(text=f"Weather: {weather_status}")
                await channel.send(embed=embed)
            except:
                pass

@tasks.loop(minutes=5)
async def update_weather():
    global weather_status
    weather_status = random.choice(WEATHER_TYPES)

@tasks.loop(minutes=5)
async def autosave():
    """Persist profiles. A 24-hour loop could never fire in a 5-hour run, so the
    streak work moved into refresh_streak() and only the save needs a timer."""
    save_state()


@tasks.loop(minutes=30)
async def routines():
    """The weekly rhythm: a daily question and the nudge before each session.

    One question a day, always the same hour, answerable in one line. On
    Wednesday the session line rides along with it, so the day gets one
    notification instead of two. Each post is guarded by date, so a 30-minute
    tick can't repeat it - and a run that starts mid-hour catches up on its
    first tick.
    """
    now = datetime.now(timezone.utc)
    channel = bot.get_channel(ROUTINE_CHANNEL_ID)
    if channel is None:
        print(f"Routine: channel {ROUTINE_CHANNEL_ID} not found")
        return
    if not channel.permissions_for(channel.guild.me).send_messages:
        print("Routine: no Send Messages permission in the routine channel")
        return

    today = now.date().isoformat()
    session = SESSIONS.get(now.weekday())

    # 1. An hour before a standing evening: the one message that has to land.
    if session and now.hour == SESSION_NUDGE_HOUR_UTC:
        guard = f"last_nudge_{now.weekday()}"
        if state_meta.get(guard) != today:
            try:
                await channel.send(session["nudge"])
            except discord.HTTPException as exc:
                print(f"Session nudge failed: {exc}")
                return
            state_meta[guard] = today
            save_state()
            return

    # 2. The daily question.
    if now.hour != DAILY_PROMPT_HOUR_UTC:
        return
    if state_meta.get("last_daily_prompt") == today:
        return

    # Rotate by day of the year, so the same weekday doesn't always get the
    # same question and the list lasts longer than a fortnight.
    prompt = WEEKLY_PROMPTS[now.timetuple().tm_yday % len(WEEKLY_PROMPTS)]
    message = f"**Today:** {prompt}"
    if session:
        message += f"\n{session['tonight']}"
    try:
        await channel.send(message)
    except discord.HTTPException as exc:
        print(f"Daily prompt failed: {exc}")
        return
    state_meta["last_daily_prompt"] = today
    save_state()

@tasks.loop(minutes=RANDOM_EVENT_MINUTES)
async def random_events():
    """Trigger random world events"""
    if not LORE_ENABLED:
        return
    if random.random() < 0.5:  # coin flip every 3 hours
        for guild in bot.guilds:
            channel = flavour_channel(guild)
            if channel:
                event_type = random.choice([
                    "treasure_found",
                    "pirate_attack",
                    "blessing",
                    "meteor_shower",
                    "bonus_hour",
                ])

                # Scene setting only. These used to promise 5000-coin claims,
                # free coin drops and 3x/10x reward windows that no command
                # actually implemented - players noticed nobody ever got paid.
                if event_type == "treasure_found":
                    embed = discord.Embed(
                        title="💎 Something glints on the tideline",
                        description="A chest has washed up somewhere on the coast. Nothing in it is scripted - go and look, then tell the others what you found.",
                        color=discord.Color.gold()
                    )
                elif event_type == "pirate_attack":
                    embed = discord.Embed(
                        title="🏴‍☠️ Sails on the horizon",
                        description="A pirate ship is drifting past the east shoal. Roleplay it out, or claim the wreck as your new base.",
                        color=discord.Color.red()
                    )
                elif event_type == "blessing":
                    embed = discord.Embed(
                        title="✨ The tide turns kind",
                        description="Flat water, clear sky, nothing trying to kill you. A good day for a long sail.",
                        color=discord.Color.gold()
                    )
                elif event_type == "meteor_shower":
                    embed = discord.Embed(
                        title="☄️ Meteor shower tonight",
                        description="Streaks of light over the north ridge. Worth climbing somewhere high for.",
                        color=discord.Color.purple()
                    )
                else:  # bonus_hour
                    embed = discord.Embed(
                        title="⚡ Golden hour",
                        description="The whole island is lit orange. Screenshot weather, nothing more.",
                        color=discord.Color.gold()
                    )

                embed.set_footer(text="Scene setting only - coins come from /fish, /explore and /daily.")

                try:
                    await channel.send(embed=embed)
                except:
                    pass

@tasks.loop(minutes=BUMP_REMINDER_MINUTES)
async def bump_reminders():
    """One daily ping at peak time, and only to people who opted in."""
    now = datetime.now(timezone.utc)
    if now.hour != BUMP_PING_HOUR_UTC:
        return
    today = now.date().isoformat()
    if state_meta.get("last_bump_ping") == today:
        return

    channel = bot.get_channel(BUMP_CHANNEL_ID)
    if channel is None or not channel.permissions_for(channel.guild.me).send_messages:
        return

    # Plain text on purpose: @everyone is denied Embed Links in #📣-bump,
    # so an embed would fail there while the Bot role's Send Messages still works.
    optional = ", ".join(f"{name} `{command}`" for name, command in BUMP_BOTS[1:])
    message = (
        f"<@&{BUMP_ROLE_ID}> **Daily bump — about 15 seconds.**\n"
        f"1. **{BUMP_BOTS[0][0]}** - `{BUMP_BOTS[0][1]}` (this is the one that sends traffic)\n"
        f"2. Optional: {optional}\n"
        f"Then `/bumped` here for {odyssey_growth.BUMP_REWARD_COINS} coins. "
        f"One ping a day — grab **Bump Crew** in #roles if you want to be called.\n"
        "_A bot can't press these for you; that is the one thing only a human can do._"
    )
    try:
        await channel.send(message)
        state_meta["last_bump_ping"] = today
        save_state()
    except discord.HTTPException:
        pass


# ===== WAKE ON ARRIVAL =====
# Every ad sends people to a server Aternos has put to sleep, and a newcomer who
# finds it offline does not come back. So the bot presses Start for them, through
# the panel's own endpoint (odyssey_aternos.py), and says so in the channel where
# "the server is up" belongs. BOOT_NOTICE_CHANNEL_ID is #event-announcements by
# default because the bot is denied Send Messages in #general on purpose.
BOOT_NOTICE_CHANNEL_ID = int(os.environ.get("BOOT_NOTICE_CHANNEL_ID", str(ROUTINE_CHANNEL_ID)))
NEWCOMER_POLL_MINUTES = int(os.environ.get("NEWCOMER_POLL_MINUTES", "2"))

# ===== STATUS WATCH =====
# Aternos stops the box once it has been empty for a few minutes, so any "we're
# up" note is stale within the hour. This loop reads the live status instead of
# guessing, and keeps #mc-chat's topic carrying the line it saw. #smp-info is
# left alone on purpose: its topic lists the addresses and how to bring the
# server up, which is true whether it is awake or asleep.
MC_CHAT_CHANNEL_ID = int(os.environ.get("MC_CHAT_CHANNEL_ID", "1486562209017630791"))
STATUS_WATCH_MINUTES = int(os.environ.get("STATUS_WATCH_MINUTES", "5"))


async def wake_for_newcomer(who=None):
    """Start the SMP, and report it where people will see it."""
    channel = bot.get_channel(BOOT_NOTICE_CHANNEL_ID)
    if not odyssey_aternos.configured():
        print("Someone arrived, but ATERNOS_SESSION / ATERNOS_SERVER are not set")
        return False

    try:
        result = await odyssey_aternos.request_start()
    except odyssey_aternos.AternosError as exc:
        print(f"Could not start the SMP: {exc}")
        if channel:
            try:
                await channel.send(
                    f"**The server didn't wake.** {str(exc)[:280]} - someone needs to "
                    f"press Start at {SERVER_PANEL_URL}")
            except discord.HTTPException:
                pass
        return False

    if result.get("started") and channel:
        lead = f"**{who} just joined.** " if who else ""
        try:
            await channel.send(
                lead + "Bringing the server up - give it a minute, then java "
                f"`{SERVER_JAVA_HOST}` or bedrock `{SERVER_BEDROCK_HOST}` "
                f"port `{SERVER_BEDROCK_PORT}`.")
        except discord.HTTPException:
            pass
    return bool(result.get("started"))


@tasks.loop(minutes=NEWCOMER_POLL_MINUTES)
async def newcomer_watch():
    """Notice an arrival without needing the privileged members intent.

    Both guild.member_count and the invite use counts are readable with the
    default intents, so a rising count or a spent invite is enough. The very
    first tick only records a baseline - otherwise every restart would look
    like a join and start a server nobody asked for.
    """
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return

    count = guild.member_count
    previous = state_meta.get("member_count")
    state_meta["member_count"] = count

    arrivals = False
    try:
        invites = await guild.invites()
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Newcomer watch could not read invites: {exc}")
        invites = None
    if invites is not None:
        previous_uses = state_meta.get("invite_uses") or {}
        if any(invite.uses and invite.uses > previous_uses.get(invite.code, 0)
               for invite in invites):
            arrivals = True
        state_meta["invite_uses"] = {i.code: (i.uses or 0) for i in invites}

    grew = previous is not None and count > previous
    save_state()

    if grew or arrivals:
        print(f"Arrival detected (members {previous} -> {count})")
        await wake_for_newcomer()


def status_topic(snapshot):
    """The #mc-chat topic, worded so it is true at the moment it is written."""
    where = (f"Java {SERVER_JAVA_HOST}:{SERVER_JAVA_PORT} · "
             f"Bedrock port {SERVER_BEDROCK_PORT}")
    if snapshot["online"]:
        aboard = (f"{snapshot['players']}/{snapshot['max']} aboard"
                  if snapshot["max"] else "open")
        return f"Open now - {aboard} · {where}"
    return (f"Sleeping - join via Dawn (free Aternos launcher) to wake it · "
            f"{where} · Bedrock: ask in Discord for a Start helper")


@tasks.loop(minutes=STATUS_WATCH_MINUTES)
async def server_watch():
    """Keep the status line, and the one "we're on" note, in step with reality.

    The first tick only records what it saw: the process restarts every five
    hours, and without that baseline each restart would announce a server that
    has been up for hours. After that, waking up is worth one message and going
    back to sleep is worth a quiet topic edit - nobody needs a ping to hear that
    a free host did the thing free hosts do.
    """
    snapshot = await asyncio.to_thread(
        odyssey_community.status_snapshot, SERVER_JAVA_HOST, SERVER_JAVA_PORT)

    previous = state_meta.get("server_online")
    if previous != snapshot["online"]:
        state_meta["server_online"] = snapshot["online"]
        save_state()

    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return

    channel = guild.get_channel(MC_CHAT_CHANNEL_ID)
    topic = status_topic(snapshot)
    if channel is not None and channel.topic != topic:
        try:
            await channel.edit(topic=topic, reason="Status watch")
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Status watch could not edit the topic: {exc}")

    if previous is None or snapshot["online"] == previous:
        return
    if not snapshot["online"]:
        print("Status watch: the server went back to sleep")
        return

    notice = guild.get_channel(BOOT_NOTICE_CHANNEL_ID)
    if notice is None:
        return
    try:
        await notice.send(
            "**The server's up.** Java `%s:%s` · Bedrock `%s` port `%s`.\n"
            "It goes back to sleep when the last person leaves - this is the window."
            % (SERVER_JAVA_HOST, SERVER_JAVA_PORT, SERVER_BEDROCK_HOST,
               SERVER_BEDROCK_PORT))
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Status watch could not post the notice: {exc}")


@bot.event
async def on_member_join(member):
    """Only fires when ENABLE_MEMBER_INTENT is set *and* the portal allows it."""
    if member.bot or member.guild.id != GUILD_ID:
        return
    seen = state_meta.setdefault("seen_members", [])
    key = str(member.id)
    returning = key in seen
    if not returning:
        seen.append(key)
        save_state()

    credit = await odyssey_growth.note_join(member, state_meta, save_state)
    if credit:
        inviter, code, total = credit
        print(f"{member.display_name} arrived on {code}, invited by "
              f"{inviter} (their {total}th)")
        odyssey_growth.reward_recruiter(get_player_data(inviter.id))
        save_state()
        try:
            await inviter.send(
                f"🎉 **{member.display_name}** joined on your invite — that's "
                f"**{total}** you've brought aboard.\n"
                f"**+{odyssey_growth.RECRUIT_REWARD_COINS} coins, "
                f"+{odyssey_growth.RECRUIT_REWARD_XP} xp.** `/recruits` has the board.")
        except (discord.Forbidden, discord.HTTPException):
            pass
    await wake_for_newcomer(member.display_name)

    # A companion says hello. DMs can be closed, so this is best-effort and
    # never blocks the join flow. The second join is where a community starts,
    # so returning members get a name and a question, not the same welcome.
    if returning:
        text = (
            f"⚓ Welcome back, {member.display_name}. How did the last build go? "
            "If we never met properly, say hi in **#introductions**.\n\n"
            "The world sleeps when empty. **Join through Dawn** — Aternos' free "
            "launcher — and it starts itself. Bedrock players can ask in Discord "
            "for someone with Start access. `/guide` lists everything I can do. 🌊"
        )
    else:
        text = (
            f"⚓ Welcome aboard **Odyssey Lands**, {member.display_name}.\n\n"
            "Three things and you're set:\n"
            "1. Read **#rules**, then grab your tags in **#roles**\n"
            "2. Say hi in **#introductions** and tell us how you found us\n"
            f"3. Join the world — Java `{SERVER_JAVA_HOST}:{SERVER_JAVA_PORT}` · "
            f"Bedrock `{SERVER_BEDROCK_HOST}` port `{SERVER_BEDROCK_PORT}`\n\n"
            "It sleeps when empty: **join through Dawn** (Aternos' free launcher) "
            "and it starts itself. Bedrock players should ask in Discord for someone "
            "with Start access. `/guide` lists everything I can do. 🌊"
        )
    try:
        await member.send(text)
    except (discord.Forbidden, discord.HTTPException):
        pass


# ===== COMMANDS =====

@bot.hybrid_command(name='profile', description="Show a player's level, coins, pet and stats")
async def profile(ctx, member: discord.Member = None):
    """Check player profile with stats!"""
    if member is None:
        member = ctx.author

    player = get_player_data(member.id)

    embed = discord.Embed(
        title=f"⛵ {member.name}'s Profile",
        description=f"Level {player['level']} {player.get('active_title', '')}",
        color=discord.Color.blue()
    )

    embed.add_field(name="💰 Balance", value=f"🪙 {player['balance']}", inline=True)
    embed.add_field(name="📊 Level", value=f"Lvl {player['level']} ({player['xp']}/{player['xp_needed']} XP)", inline=True)
    embed.add_field(name="🎣 Catches", value=f"{player['catches']} fish", inline=True)
    embed.add_field(name="🗺️ Explored", value=f"{player['explored']} locations", inline=True)
    embed.add_field(name="🏆 Achievements", value=f"{len(player['achievements'])} unlocked", inline=True)
    embed.add_field(name="🐾 Pet", value=player['pet'] if player['pet'] else "None", inline=True)

    stats = player["stats"]
    embed.add_field(name="📈 Stats", value=f"""
    Total Coins: {stats['total_coins_earned']}
    Total Fish: {stats['total_fish_caught']}
    Duels: {stats['total_duels']} ({stats['duel_wins']} wins)
    Games: {stats['games_played']} ({stats['games_won']} wins)
    Quests: {stats['quests_completed']}
    """, inline=False)

    embed.add_field(name="📅 Streak", value=f"{player['login_streak']} days", inline=True)
    embed.add_field(name="🎯 Guild", value=player['guild'] if player['guild'] else "None", inline=True)

    await ctx.send(embed=embed)

@bot.hybrid_command(name='fish', description="Cast a line and catch a fish")
async def fish(ctx):
    """Cast a line and catch fish!"""
    player = get_player_data(ctx.author.id)
    pet_bonus = pet_bonus_for(player)

    if random.random() < 0.7:
        rarity_roll = random.random()
        if rarity_roll < 0.6:
            fish_type = random.choice([f for f in FISH if FISH[f]["rarity"] == "common"])
        elif rarity_roll < 0.85:
            fish_type = random.choice([f for f in FISH if FISH[f]["rarity"] == "rare"])
        elif rarity_roll < 0.95:
            fish_type = random.choice([f for f in FISH if FISH[f]["rarity"] == "epic"])
        else:
            fish_type = random.choice([f for f in FISH if FISH[f]["rarity"] == "legendary"])

        fish_info = FISH[fish_type]
        value = int(fish_info["value"] * pet_bonus)
        xp = int(fish_info["xp"] * (1 + player['level'] / 10))

        player["inventory"].append(fish_type)
        player["balance"] += value
        player["catches"] += 1
        player["xp"] += xp
        player["stats"]["total_coins_earned"] += value
        player["stats"]["total_fish_caught"] += 1

        levels = 0
        while player["xp"] >= player["xp_needed"]:
            player["xp"] -= player["xp_needed"]
            player["level"] += 1
            player["xp_needed"] = int(player["xp_needed"] * 1.15)
            levels += 1

        result = record_activity(player, "fish", 1, coins=value)
        level_result = grant_levels(player, levels)
        result["quests"] += level_result["quests"]
        result["achievements"] += level_result["achievements"]

        embed = discord.Embed(
            title=f"Caught: {fish_type}",
            description=f"{fish_info['emoji']} **+{value} coins** | **+{xp} XP**",
            color=discord.Color.blue()
        )
        embed.add_field(name="Total Catches", value=player["catches"])
        embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
        embed.add_field(name="Level", value=f"Lvl {player['level']} ({player['xp']}/{player['xp_needed']} XP)")
    else:
        embed = discord.Embed(
            title="Nothing on the line",
            description="It got away. Cast again.",
            color=discord.Color.red()
        )
        result = record_activity(player)

    embed.set_footer(text=f"Weather: {weather_status}")
    add_progress(embed, result)
    await ctx.send(embed=embed)

@bot.hybrid_command(name='explore', description="Explore an ocean location for coins and XP")
async def explore(ctx):
    """Explore mysterious locations!"""
    player = get_player_data(ctx.author.id)
    location = random.choice(EXPLORE_LOCATIONS)
    pet_bonus = pet_bonus_for(player)

    reward = int(random.randint(location["reward"][0], location["reward"][1]) * pet_bonus)
    xp = int(location["xp"] * (1 + player['level'] / 10))

    treasure = random.random() < 0.06
    if treasure:
        reward += 250
        player["stats"]["treasures_found"] = player["stats"].get("treasures_found", 0) + 1

    player["balance"] += reward
    player["explored"] += 1
    player["xp"] += xp
    player["stats"]["total_coins_earned"] += reward

    levels = 0
    while player["xp"] >= player["xp_needed"]:
        player["xp"] -= player["xp_needed"]
        player["level"] += 1
        player["xp_needed"] = int(player["xp_needed"] * 1.15)
        levels += 1

    result = record_activity(player, "explore", 1, coins=reward)
    level_result = grant_levels(player, levels)
    result["quests"] += level_result["quests"]
    result["achievements"] += level_result["achievements"]

    description = f"*{location['description']}*\n\n**Found {reward} coins!** | **+{xp} XP**"
    if treasure:
        description += "\n💎 **A hidden treasure!** +250 bonus coins."

    embed = discord.Embed(
        title=f"⛵ Explored {location['name']}! {location['emoji']}",
        description=description,
        color=discord.Color.green()
    )
    embed.add_field(name="Total Explorations", value=player["explored"])
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    embed.add_field(name="Level", value=f"Lvl {player['level']} ({player['xp']}/{player['xp_needed']} XP)")
    embed.set_footer(text=f"Weather: {weather_status}")
    add_progress(embed, result)
    await ctx.send(embed=embed)

@bot.hybrid_command(name='daily', description="Claim your daily coins, streak bonus included")
async def daily(ctx):
    """Claim your daily bonus!"""
    player = get_player_data(ctx.author.id)

    today = datetime.now().date()
    last_bonus = player.get("daily_bonus", 0)

    if isinstance(last_bonus, str):
        last_bonus_date = datetime.fromisoformat(last_bonus).date()
    else:
        last_bonus_date = None

    if last_bonus_date == today:
        await ctx.send("Already claimed today. Back tomorrow.")
        return

    # Base bonus + streak bonus
    base_bonus = 100
    streak_bonus = player["login_streak"] * 50
    total_bonus = base_bonus + streak_bonus

    player["balance"] += total_bonus
    player["daily_bonus"] = datetime.now().isoformat()

    result = record_activity(player, coins=total_bonus)

    embed = discord.Embed(
        title="Daily coins",
        description=f"**+{total_bonus}** ({base_bonus} base + {streak_bonus} streak)",
        color=discord.Color.gold()
    )
    embed.add_field(name="Login Streak", value=f"🔥 {player['login_streak']} days", inline=True)
    embed.add_field(name="New Balance", value=f"🪙 {player['balance']}", inline=True)
    add_progress(embed, result)
    await ctx.send(embed=embed)

@bot.hybrid_command(name='duel', description="Duel another member for coins and XP")
async def duel(ctx, opponent: discord.Member):
    """Challenge someone to a duel! The stake moves, it is not minted."""
    if opponent.bot:
        await ctx.send("Bots don't duel.")
        return
    if opponent.id == ctx.author.id:
        await ctx.send("You can't duel yourself.")
        return

    challenger = get_player_data(ctx.author.id)
    opponent_data = get_player_data(opponent.id)

    challenger["stats"]["total_duels"] += 1
    opponent_data["stats"]["total_duels"] += 1

    challenger_power = challenger["level"] + random.randint(1, 20)
    opponent_power = opponent_data["level"] + random.randint(1, 20)
    challenger_wins = challenger_power > opponent_power

    winner, loser = (challenger, opponent_data) if challenger_wins else (opponent_data, challenger)
    winner_member = ctx.author if challenger_wins else opponent
    loser_member = opponent if challenger_wins else ctx.author

    # A real transfer: the stake leaves the loser. Nothing is created.
    stake = min(max(50, int(loser["balance"] * 0.1)), loser["balance"])
    loser["balance"] -= stake
    winner["balance"] += stake
    winner["stats"]["duel_wins"] += 1
    winner["xp"] += 50

    result = record_activity(winner, "duel_win", 1, coins=stake)

    embed = discord.Embed(
        title="⚔️ Duel Complete!",
        description=f"🏆 {winner_member.mention} defeated {loser_member.mention}!",
        color=discord.Color.green() if challenger_wins else discord.Color.red()
    )
    embed.add_field(name="Stake", value=f"**{stake} coins** to the winner | **+50 XP**")
    embed.add_field(
        name="Balance",
        value=(f"{winner_member.display_name}: 🪙 {winner['balance']} · "
               f"{loser_member.display_name}: 🪙 {loser['balance']}"),
        inline=False)
    add_progress(embed, result)
    await ctx.send(embed=embed)

@bot.hybrid_command(name='blackjack', description="Play a hand of blackjack (default bet 25)")
async def blackjack(ctx, bet: int = None):
    """Play blackjack with a real stake."""
    player = get_player_data(ctx.author.id)
    stake = resolve_bet(player, bet)
    if stake is None:
        await ctx.send(f"You need at least {DEFAULT_BET} coins to play. `/daily` pays for itself.")
        return

    player_score = random.randint(10, 21)
    dealer_score = random.randint(10, 21)
    player["stats"]["games_played"] += 1

    won = False
    if player_score > dealer_score:
        won = True
        payout = stake * 2
        player["balance"] += payout
        player["stats"]["games_won"] += 1
        description = f"🏆 You win **{payout} coins**! ({player_score} vs {dealer_score})"
        color = discord.Color.green()
    elif player_score == dealer_score:
        player["balance"] += stake
        description = f"🤝 Push — stake returned. ({player_score})"
        color = discord.Color.blue()
    else:
        description = f"❌ Dealer wins. You lose **{stake} coins**. ({player_score} vs {dealer_score})"
        color = discord.Color.red()

    embed = discord.Embed(title="♠️ Blackjack", description=description, color=color)
    embed.add_field(name="Stake", value=f"{stake} coins")
    embed.add_field(name="Your Score", value=player_score)
    embed.add_field(name="Dealer Score", value=dealer_score)
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    add_progress(embed, record_activity(player, "blackjack_win" if won else None))
    await ctx.send(embed=embed)

@bot.hybrid_command(name='slots', description="Spin the slot machine (default bet 25)")
async def slots(ctx, bet: int = None):
    """Spin the slot machine with a stake."""
    player = get_player_data(ctx.author.id)
    stake = resolve_bet(player, bet)
    if stake is None:
        await ctx.send(f"You need at least {DEFAULT_BET} coins. `/daily` is free money.")
        return

    symbols = ["🍎", "🍊", "🍋", "🎰", "💎", "👑"]
    spin = [random.choice(symbols) for _ in range(3)]
    player["stats"]["games_played"] += 1

    multiplier = 0
    if spin[0] == spin[1] == spin[2]:
        multiplier = 50 if spin[0] == "💎" else 30 if spin[0] == "👑" else 8
        player["stats"]["games_won"] += 1
        outcome = "🎉 JACKPOT!"
    elif spin[0] == spin[1] or spin[1] == spin[2]:
        multiplier = 2
        player["stats"]["games_won"] += 1
        outcome = "✨ Two match!"
    else:
        outcome = "❌ No match."

    payout = stake * multiplier
    player["balance"] += payout
    result_text = (f"{outcome} Won **{payout} coins**." if payout
                   else f"{outcome} Lost **{stake} coins**.")

    embed = discord.Embed(
        title="🎰 SLOTS",
        description=f"**{spin[0]} | {spin[1]} | {spin[2]}**",
        color=discord.Color.gold() if payout else discord.Color.red())
    embed.add_field(name="Result", value=result_text)
    embed.add_field(name="Stake", value=f"{stake}")
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    add_progress(embed, record_activity(player))
    await ctx.send(embed=embed)

@bot.hybrid_command(name='coin_flip', description="Flip a coin (default bet 25)")
async def coin_flip(ctx, bet: int = None):
    """Flip a coin for a stake."""
    player = get_player_data(ctx.author.id)
    stake = resolve_bet(player, bet)
    if stake is None:
        await ctx.send(f"You need at least {DEFAULT_BET} coins. `/daily` is free money.")
        return
    player["stats"]["games_played"] += 1

    if random.random() < 0.5:
        payout = stake * 2
        player["balance"] += payout
        player["stats"]["games_won"] += 1
        description = f"🪙 **Heads!** You won **{payout} coins** (stake {stake})."
        color = discord.Color.green()
    else:
        description = f"🪙 **Tails.** You lost **{stake} coins**."
        color = discord.Color.red()

    embed = discord.Embed(title="Coin flip", description=description, color=color)
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    add_progress(embed, record_activity(player))
    await ctx.send(embed=embed)


@bot.hybrid_command(name='dice', description="Roll a die (default bet 25, 4+ wins)")
async def dice(ctx, bet: int = None):
    """Roll the dice against a stake."""
    player = get_player_data(ctx.author.id)
    stake = resolve_bet(player, bet)
    if stake is None:
        await ctx.send(f"You need at least {DEFAULT_BET} coins. `/daily` is free money.")
        return

    roll = random.randint(1, 6)
    player["stats"]["games_played"] += 1
    won = roll >= 4
    if won:
        payout = stake * 2
        player["balance"] += payout
        player["stats"]["games_won"] += 1
        description = f"🎲 Rolled **{roll}** — you win **{payout} coins**!"
        color = discord.Color.green()
    else:
        description = f"🎲 Rolled **{roll}** — you lose **{stake} coins**."
        color = discord.Color.red()

    embed = discord.Embed(title="Dice", description=description, color=color)
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    add_progress(embed, record_activity(player, "dice_win" if won else None))
    await ctx.send(embed=embed)


@bot.hybrid_command(name='roulette', description="Spin the roulette wheel (default bet 25)")
async def roulette(ctx, bet: int = None):
    """Spin the wheel with a stake."""
    player = get_player_data(ctx.author.id)
    stake = resolve_bet(player, bet)
    if stake is None:
        await ctx.send(f"You need at least {DEFAULT_BET} coins. `/daily` is free money.")
        return

    multiplier = random.choice([0, 0.5, 1, 1.5, 2, 3, 5])
    payout = int(stake * multiplier)
    player["balance"] += payout
    player["stats"]["games_played"] += 1
    if multiplier > 1:
        player["stats"]["games_won"] += 1

    if multiplier == 0:
        description = f"🎡 No win. Lost **{stake} coins**."
        color = discord.Color.red()
    elif multiplier == 1:
        description = "🎡 Break even — stake returned."
        color = discord.Color.blue()
    else:
        description = f"🎡 **{multiplier}x!** Won **{payout} coins**."
        color = discord.Color.green()

    embed = discord.Embed(title="Roulette", description=description, color=color)
    embed.add_field(name="Stake", value=f"{stake}")
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    add_progress(embed, record_activity(player))
    await ctx.send(embed=embed)

def _ensure_quests(player):
    """Keep three active quests, filling empty slots from the pool."""
    quests = player.setdefault("quests", {})
    pool = [q for q in QUESTS if q["id"] not in quests]
    random.shuffle(pool)
    while len(quests) < 3 and pool:
        quest = pool.pop()
        quests[quest["id"]] = {"progress": 0, "completed": False}
    return quests


@bot.hybrid_command(name='quest', description="Show your quests; '/quest claim' collects finished ones")
async def quest(ctx, action: str = None):
    """View, and claim, the three active quests."""
    player = get_player_data(ctx.author.id)
    quests = _ensure_quests(player)

    if (action or "").lower() == "claim":
        claimed, total = [], 0
        for quest_id, quest_data in list(quests.items()):
            if not quest_data.get("completed"):
                continue
            info = next((q for q in QUESTS if q["id"] == quest_id), None)
            del quests[quest_id]
            if info is None:
                continue
            total += info["reward"]
            claimed.append(f"**{info['name']}** +{info['reward']}")
            player["balance"] += info["reward"]
            player["stats"]["total_coins_earned"] += info["reward"]
            player["stats"]["quests_completed"] += 1

        _ensure_quests(player)
        result = record_activity(player)
        if not claimed:
            await ctx.send("Nothing to claim yet. Progress shows on `/quest`.")
            return
        embed = discord.Embed(
            title="📋 Quests claimed",
            description="\n".join(claimed) + f"\n\n**+{total} coins**",
            color=discord.Color.green(),
        )
        embed.add_field(name="New quests", value="Three fresh ones are ready — `/quest`.", inline=False)
        add_progress(embed, result)
        await ctx.send(embed=embed)
        return

    embed = discord.Embed(title="📋 Active Quests", color=discord.Color.purple())
    claimable = 0
    for quest_id, quest_data in quests.items():
        quest_info = next((q for q in QUESTS if q["id"] == quest_id), None)
        if not quest_info:
            continue
        progress = quest_data.get("progress", 0)
        if quest_data.get("completed"):
            claimable += 1
            status = "✅ ready — `/quest claim`"
        else:
            status = f"{progress}/{quest_info['target']}"
        embed.add_field(
            name=quest_info["name"],
            value=f"{quest_info['description']}\n💰 {quest_info['reward']} coins · {status}",
            inline=False,
        )
    if claimable:
        embed.set_footer(text=f"{claimable} ready to claim")
    await ctx.send(embed=embed)

@bot.hybrid_command(name='pet', description="Browse, adopt, upgrade or inspect pets")
async def pet(ctx, action=None, pet_name=None):
    """Manage your pet!"""
    player = get_player_data(ctx.author.id)

    if action == "shop":
        embed = discord.Embed(title="🐾 Pet Shop", color=discord.Color.purple())
        for key, pet_info in PETS.items():
            embed.add_field(
                name=pet_info["name"],
                value=f"Cost: {pet_info['cost']} coins\nBonus: {int((pet_info['bonus']-1)*100)}%\nAbility: {pet_info['ability']}",
                inline=False
            )
        embed.add_field(name="Usage", value="`/pet adopt <name>` · `/pet upgrade`", inline=False)
        await ctx.send(embed=embed)

    elif action == "adopt" and pet_name:
        pet_name = pet_name.lower()
        if pet_name not in PETS:
            await ctx.send("No pet by that name. `/pet shop` lists them.")
            return

        pet_info = PETS[pet_name]
        if player["balance"] < pet_info["cost"]:
            await ctx.send(f"That costs {pet_info['cost']}. You have {player['balance']}.")
            return

        player["balance"] -= pet_info["cost"]
        player["pet"] = pet_name
        player["pet_level"] = 1

        embed = discord.Embed(
            title=f"Adopted {pet_info['name']}",
            description=f"**{int((pet_info['bonus']-1)*100)}% bonus** from now on. `/pet upgrade` makes it stronger.",
            color=discord.Color.purple(),
        )
        add_progress(embed, record_activity(player))
        await ctx.send(embed=embed)

    elif action == "upgrade":
        if not player["pet"]:
            await ctx.send("You don't have a pet yet. `/pet shop` has them.")
            return
        if player["pet_level"] >= 25:
            await ctx.send("Your pet is already at the top level (25).")
            return

        cost = 250 * player["pet_level"]
        if player["balance"] < cost:
            await ctx.send(f"Upgrading to level {player['pet_level'] + 1} costs {cost}. "
                           f"You have {player['balance']}.")
            return

        player["balance"] -= cost
        player["pet_level"] += 1
        embed = discord.Embed(
            title=f"🐾 {PETS[player['pet']]['name']} is level {player['pet_level']}",
            description=(f"Bonus is now **{int((pet_bonus_for(player)-1)*100)}%**. "
                         f"Next upgrade: {250 * player['pet_level']} coins."),
            color=discord.Color.purple(),
        )
        embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
        add_progress(embed, record_activity(player))
        await ctx.send(embed=embed)

    elif action == "info":
        if not player["pet"]:
            await ctx.send("You don't have a pet yet. `/pet shop` has them.")
            return

        pet_info = PETS[player["pet"]]
        embed = discord.Embed(
            title=f"🐾 Your Pet: {pet_info['name']}",
            description=(f"Level: {player['pet_level']}\nAbility: {pet_info['ability']}\n"
                         f"Bonus: {int((pet_bonus_for(player)-1)*100)}%"),
            color=discord.Color.purple()
        )
        await ctx.send(embed=embed)

    else:
        embed = discord.Embed(title="🐾 Pet Commands", description="""
        `/pet shop` - Browse available pets
        `/pet adopt <name>` - Adopt a pet
        `/pet upgrade` - Spend coins to raise its bonus
        `/pet info` - View your pet
        """, color=discord.Color.purple())
        await ctx.send(embed=embed)

@bot.hybrid_command(name='achievements', description="Show achievements and progress")
async def achievements(ctx, member: discord.Member = None):
    """View achievements!"""
    if member is None:
        member = ctx.author

    player = get_player_data(member.id)

    embed = discord.Embed(title=f"🏆 {member.name}'s Achievements", color=discord.Color.gold())

    for achievement_id, achievement_info in ACHIEVEMENTS.items():
        if achievement_id in player["achievements"]:
            status = "✅"
        else:
            status = "🔒"
        embed.add_field(
            name=f"{status} {achievement_info['name']}",
            value=f"{achievement_info['description']}\n💰 {achievement_info['reward']} coins",
            inline=False
        )

    embed.add_field(name="Total Unlocked", value=f"{len(player['achievements'])}/{len(ACHIEVEMENTS)}", inline=False)

    await ctx.send(embed=embed)

TITLE_COST = 250


@bot.hybrid_command(name='title', description="Set the title shown on your profile")
async def title(ctx, title_name=None):
    """Buy a title once, then equip it freely."""
    player = get_player_data(ctx.author.id)
    owned = player.setdefault("titles", [])

    if title_name is None:
        embed = discord.Embed(title="👑 Titles", color=discord.Color.gold())
        for key, text in TITLES.items():
            mark = "✅" if key in owned else f"{TITLE_COST} coins"
            embed.add_field(name=f"{mark} · {text}", value=f"`{key}`", inline=False)
        embed.add_field(name="Usage", value="`/title <name>` — the first equip costs coins, after that it's yours.", inline=False)
        await ctx.send(embed=embed)
        return

    key = title_name.lower()
    if key not in TITLES:
        await ctx.send("No title by that name. `/title` lists them.")
        return

    bought = key not in owned
    if bought:
        if player["balance"] < TITLE_COST:
            await ctx.send(f"That title costs {TITLE_COST} coins. You have {player['balance']}.")
            return
        player["balance"] -= TITLE_COST
        owned.append(key)

    player["active_title"] = TITLES[key]
    suffix = f" (−{TITLE_COST} coins)" if bought else ""
    embed = discord.Embed(
        title="Title equipped",
        description=f"{player['active_title']}{suffix}",
        color=discord.Color.gold(),
    )
    embed.add_field(name="Balance", value=f"🪙 {player['balance']}")
    await ctx.send(embed=embed)

@bot.hybrid_command(name='leaderboard', description="Top 10 explorers by coins")
async def leaderboard(ctx):
    """View the leaderboard!"""
    if not player_data:
        await ctx.send("Nobody's on the board yet.")
        return

    sorted_players = sorted(player_data.items(), key=lambda x: x[1]["balance"], reverse=True)[:10]

    embed = discord.Embed(title="🏆 Odyssey Lands Leaderboard", description="Top 10 Richest Explorers", color=discord.Color.gold())

    for idx, (user_id, data) in enumerate(sorted_players, 1):
        try:
            user = await bot.fetch_user(user_id)
            embed.add_field(
                name=f"#{idx} - {user.name}",
                value=f"🪙 {data['balance']} | Lvl {data['level']} | 🎣 {data['catches']} catches",
                inline=False
            )
        except:
            pass

    await ctx.send(embed=embed)

@bot.hybrid_command(name='inventory', description="Show a player's fish and coins")
async def inventory(ctx, member: discord.Member = None):
    """Check inventory!"""
    if member is None:
        member = ctx.author

    player = get_player_data(member.id)

    embed = discord.Embed(title=f"🎒 {member.name}'s Inventory", color=discord.Color.purple())

    if player["inventory"]:
        fish_count = {}
        for fish in player["inventory"]:
            fish_count[fish] = fish_count.get(fish, 0) + 1

        inventory_text = ""
        for fish, count in fish_count.items():
            emoji = FISH[fish]["emoji"]
            inventory_text += f"{emoji} **{fish}** x{count}\n"

        embed.add_field(name="Fish Caught", value=inventory_text, inline=False)
    else:
        embed.add_field(name="Fish Caught", value="*Empty... time to go fishing!*")

    embed.add_field(name="💰 Balance", value=f"🪙 {player['balance']} coins")
    embed.add_field(name="🎣 Total Catches", value=player["catches"])
    embed.add_field(name="⛵ Locations Explored", value=player["explored"])

    await ctx.send(embed=embed)

@bot.hybrid_command(name='weather', description="Current ocean weather")
async def weather(ctx):
    """Check weather!"""
    embed = discord.Embed(title="🌊 Ocean Weather", description=f"Current Conditions: **{weather_status}**", color=discord.Color.blue())

    weather_descriptions = {
        "Calm": "Flat water, no wind.",
        "Stormy": "Rough swell, bad visibility.",
        "Misty": "Fog on the water.",
        "Sunny": "Clear sky.",
        "Foggy": "Low visibility.",
        "Magical": "Something in the air.",
        "Cursed": "The water looks wrong.",
        "Blessed": "Kind weather for once.",
    }

    embed.add_field(name="Conditions", value=weather_descriptions.get(weather_status, "Unknown"))
    await ctx.send(embed=embed)

@bot.hybrid_command(name='events', description="What's coming up on the Odyssey Lands calendar")
async def events_cmd(ctx):
    """Upcoming Discord scheduled events, so the calendar is one command away."""
    guild = ctx.guild
    if guild is None:
        await ctx.send("Events only work inside Odyssey Lands.")
        return
    try:
        listed = await guild.fetch_scheduled_events(with_counts=True)
    except (discord.Forbidden, discord.HTTPException):
        listed = guild.scheduled_events
    upcoming = sorted(
        (e for e in listed if e.status != discord.EventStatus.completed),
        key=lambda e: e.start_time,
    )[:5]
    if not upcoming:
        await ctx.send("Nothing on the calendar yet — watch #event-announcements.")
        return
    embed = discord.Embed(
        title="🗓️ Coming up on Odyssey Lands",
        color=discord.Color.teal(),
    )
    for event in upcoming:
        value = discord.utils.format_dt(event.start_time, style="F")
        if event.description:
            value += "\n" + event.description
        embed.add_field(name=event.name, value=value[:1000], inline=False)
    await ctx.send(embed=embed)


@bot.hybrid_command(name='help_odyssey', description="Full Tidewarden command guide")
async def help_odyssey(ctx):
    """Every command, with the prefix and slash names."""
    embed = discord.Embed(
        title="⛵ Tidewarden — command guide",
        description=(
            "Every command works both ways: slash (`/fish`) or prefix (`!fish`). "
            "Slash is easier — type `/` and Discord shows the list with descriptions.\n\n"
            "**New here?** Start with `/profile`, then `/fish` and `/daily`."
        ),
        color=discord.Color.blue(),
    )

    embed.add_field(name="🎣 SMP and server", value=(
        "`/start` — is the server online, and how to start it if not\n"
        "`/server` — addresses, ports and live status\n"
        "`/wake` — press Start on the Aternos panel (5 min cooldown)\n"
        "`/events` — what's coming up on the calendar\n"
        "`/roles` — the self-serve role menu\n"
        "`/guide` — this guide"
    ), inline=False)

    embed.add_field(name="🎮 Core", value=(
        "`/fish` — catch something\n"
        "`/explore` — visit a location for coins and XP\n"
        "`/daily` — daily coins, bigger with a streak\n"
        "`/duel @player` — duel for coins\n"
        "`/profile [@player]` — level, coins, pet, stats"
    ), inline=False)

    embed.add_field(name="🎰 Mini-games", value=(
        "`/blackjack` · `/slots` · `/coin_flip` · `/dice` · `/roulette`\n"
        "All take a stake (default 25) — `/dice 100` to raise it."
    ), inline=False)

    embed.add_field(name="🎯 Progression", value=(
        "`/quest` — your active quests\n"
        "`/quest claim` — collect finished ones, get new ones\n"
        "`/achievements [@player]` — unlocked and locked\n"
        "`/title [name]` — titles cost 250 coins once\n"
        "`/pet [shop|adopt|upgrade|info]` — pets and their bonuses"
    ), inline=False)

    embed.add_field(name="🧭 Companion", value=(
        "`/lore [topic]` — ask about districts, ranks, landmarks\n"
        "`/onboard` — your three-step welcome checklist"
    ), inline=False)

    embed.add_field(name="📊 Info", value=(
        "`/inventory [@player]` · `/leaderboard` · `/weather`\n"
        "`/vote` — where to vote, and your claim\n"
        "`/bumped` — claim coins after bumping the listings\n"
        "`/recruits` — who has brought the most people here\n"
        "_Bump or invite and you earn coins: +200 per bump (3/day), "
        "+500 per recruited member._"
    ), inline=False)

    embed.add_field(name="📌 Notes", value=(
        "• Profiles are written to the state file after every command and carried "
        "between runs with the Actions cache. The cache starts empty after this "
        "change, and GitHub evicts it if the bot is idle for about a week.\n"
        "• The ambient ocean events in #event-announcements are flavour only — "
        "no rewards are attached to them.\n"
        "• `/wake` can press Start on the Aternos panel (five-minute cooldown). "
        "Anyone with Aternos share access can also start it by hand."
    ), inline=False)

    await ctx.send(embed=embed)


@bot.hybrid_command(name='guide', description="The full Tidewarden command guide")
async def guide(ctx):
    """Same guide as /help_odyssey, posted as a normal message people can pin."""
    await help_odyssey.callback(ctx)


# ===== WIRING =====
odyssey_community.register(bot, {
    "name": SERVER_NAME,
    "java_host": SERVER_JAVA_HOST,
    "java_port": SERVER_JAVA_PORT,
    "bedrock_host": SERVER_BEDROCK_HOST,
    "bedrock_port": SERVER_BEDROCK_PORT,
    "panel_url": SERVER_PANEL_URL,
    "invite": SERVER_DISCORD_INVITE,
    "wake": wake_for_newcomer,
    "wake_cooldown": odyssey_aternos.seconds_until_allowed,
})

odyssey_growth.register(bot, {
    "guild_id": GUILD_ID,
    "state": state_meta,
    "save": save_state,
    "player": get_player_data,
})

# /lore, /onboard, the automatic checklist ticks and the weekly ship's log.
companion_ship_log = odyssey_companion.register(bot, {
    "guild_id": GUILD_ID,
    "state": state_meta,
    "save": save_state,
    "routine_channel_id": ROUTINE_CHANNEL_ID,
})


async def setup_hook():
    """Registered before the gateway connects: load profiles, re-attach the role
    menus, and publish the slash commands so they appear immediately."""
    load_state()
    bot.add_view(odyssey_community.RolePanelView())

    guild = discord.Object(id=GUILD_ID)
    try:
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        print(f"Synced {len(synced)} slash command(s) to guild {GUILD_ID}")
    except discord.HTTPException as exc:
        print(f"Guild slash sync failed ({exc}); trying a global sync instead")
        try:
            synced = await bot.tree.sync()
            print(f"Synced {len(synced)} slash command(s) globally "
                  "(Discord can take up to an hour to show these)")
        except discord.HTTPException as fallback_exc:
            print(f"Global slash sync failed too: {fallback_exc}")

    asyncio.create_task(run_budget_watchdog())


async def run_budget_watchdog():
    """Stop cleanly before the next cron run starts, so two bots never answer the
    same command. The old workflow ran 350 minutes on a 300-minute schedule.

    On an always-on host set RUN_BUDGET_MINUTES=0 to disable this: there is no
    next cron run to race, and the process should simply keep running.
    """
    if RUN_BUDGET_MINUTES <= 0:
        print("Run budget disabled - running until stopped.")
        return
    await asyncio.sleep(RUN_BUDGET_MINUTES * 60)
    print(f"Run budget of {RUN_BUDGET_MINUTES} minutes reached — saving and stopping.")
    save_state()
    await bot.close()


bot.setup_hook = setup_hook

# Run bot
if __name__ == '__main__':
    try:
        import dotenv
        dotenv.load_dotenv()
    except ImportError:
        pass
    token = os.environ.get('DISCORD_TOKEN')
    if not token or token == 'YOUR_BOT_TOKEN_HERE':
        print("DISCORD_TOKEN environment variable is not set. Refusing to start.")
        raise SystemExit("DISCORD_TOKEN environment variable is not set.")
    bot.run(token)
