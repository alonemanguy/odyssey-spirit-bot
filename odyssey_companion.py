"""Companion layer for Tidewarden.

Three things that make the bot feel like a crewmate rather than a command list:

* ``/lore``    - answers questions about the districts, ranks and landmarks, from
                 the same copy the website uses.
* ``/onboard`` - a three-step checklist per newcomer, marked automatically.
* Ship's log   - a weekly recap of what was actually posted in #builds and
                 #screenshots, so quiet weeks still show progress.

Nothing here imports odyssey_bot, so running the bot file as __main__ cannot pull
in a second copy of anything.
"""

import os
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import tasks

from odyssey_data import LORE_TOPICS, ROLE_MENUS

# ===== CHANNELS =====
BUILDS_CHANNEL_ID = int(os.environ.get("BUILDS_CHANNEL_ID", "1345974994584207361"))
SCREENSHOTS_CHANNEL_ID = int(os.environ.get("SCREENSHOTS_CHANNEL_ID", "1345972274729320548"))
INTRO_CHANNEL_ID = int(os.environ.get("INTRO_CHANNEL_ID", "1556686325435080765"))

# Sunday 20:00 UTC+3, after the weekend build night has had a chance to land.
SHIP_LOG_WEEKDAY = 6        # Monday=0 ... Sunday=6
SHIP_LOG_HOUR_UTC = int(os.environ.get("SHIP_LOG_HOUR_UTC", "17"))

ONBOARD_STEPS = ("roles", "intro", "played")


def _best_topic(question):
    """Pick the lore entry the question is most likely about, or None."""
    text = (question or "").lower()
    best_name, best_score = None, 0
    for name, entry in LORE_TOPICS.items():
        score = sum(1 for keyword in entry["keywords"] if keyword in text)
        if name in text:
            score += 3
        if score > best_score:
            best_name, best_score = name, score
    return best_name if best_score > 0 else None


def register(bot, cfg):
    """Attach the companion commands, listeners and the weekly ship's log.

    Returns the ship's-log loop so the caller can start it in on_ready with the
    other loops (starting a loop before the event loop runs raises).
    """
    state = cfg["state"]
    save = cfg["save"]

    def onboard_record(user_id):
        records = state.setdefault("onboarding", {})
        return records.setdefault(str(user_id), {})

    def mark(user_id, step):
        """Return True only the first time a step is marked."""
        record = onboard_record(user_id)
        if record.get(step):
            return False
        record[step] = True
        save()
        return True

    def finished(record):
        return all(record.get(step) for step in ONBOARD_STEPS)

    async def maybe_congratulate(member):
        record = onboard_record(member.id)
        if not finished(record):
            return
        try:
            await member.send(
                "⚓ That's all three — welcome aboard, properly.\n\n"
                "Try `/quest` for your first objectives, or `/profile` to see where "
                "you stand. If you want a job: `/lore districts` is a map of the world."
            )
        except (discord.Forbidden, discord.HTTPException):
            pass

    # ===== /lore =====
    @bot.hybrid_command(name="lore", description="Ask about Odyssey Lands — districts, ranks, landmarks")
    async def lore_cmd(ctx, *, question: str = None):
        """Answer from the same copy the website uses."""
        if not question:
            names = ", ".join(f"`{name}`" for name in LORE_TOPICS)
            embed = discord.Embed(
                title="📖 What would you like to know?",
                description=(
                    "Ask `/lore` with a topic in it, for example:\n"
                    "`/lore districts` · `/lore ranks` · `/lore first light`\n\n"
                    f"Topics: {names}"
                ),
                color=discord.Color.teal(),
            )
            await ctx.send(embed=embed)
            return

        name = _best_topic(question)
        if name is None:
            await ctx.send(
                "I don't have that one yet. Try `/lore districts`, `/lore ranks`, "
                "`/lore landmarks` or `/lore how to join`."
            )
            return

        embed = discord.Embed(
            title=f"📖 {name.title()}",
            description=LORE_TOPICS[name]["text"],
            color=discord.Color.teal(),
        )
        embed.set_footer(text="Ask /lore again, or /guide for everything I can do.")
        await ctx.send(embed=embed)

    # ===== /onboard =====
    @bot.hybrid_command(name="onboard", description="Your three-step welcome checklist")
    async def onboard_cmd(ctx):
        """Show the newcomer checklist, ticked from real activity."""
        record = onboard_record(ctx.author.id)
        labels = {
            "roles": "Pick your roles in **#roles**",
            "intro": "Say hi in **#introductions**",
            "played": "Play once — `/fish` or `/daily`",
        }
        lines = [
            ("✅ " if record.get(step) else "⬜ ") + labels[step]
            for step in ONBOARD_STEPS
        ]
        embed = discord.Embed(
            title="⚓ Your first three steps",
            description="\n".join(lines),
            color=discord.Color.teal(),
        )
        if finished(record):
            embed.set_footer(text="All done — welcome aboard, properly.")
        else:
            embed.set_footer(text="One line each. No rush.")
        await ctx.send(embed=embed)

    # ===== AUTOMATIC TICKS =====
    menu_role_ids = {
        role_id
        for _, _, _, roles in ROLE_MENUS
        for role_id, _, _ in roles
    }

    @bot.listen("on_member_update")
    async def on_roles_changed(before, after):
        if after.bot or before.roles == after.roles:
            return
        added = {role.id for role in after.roles} - {role.id for role in before.roles}
        if added & menu_role_ids and mark(after.id, "roles"):
            await maybe_congratulate(after)

    @bot.listen("on_message")
    async def on_intro(message):
        if message.author.bot or message.guild is None:
            return
        if message.channel.id != INTRO_CHANNEL_ID:
            return
        if len(message.content.strip()) < 4 and not message.attachments:
            return
        if mark(message.author.id, "intro"):
            await maybe_congratulate(message.author)
        text = (message.content or "").lower()
        for key, label in (
            ("reddit", "Reddit"),
            ("disboard", "DISBOARD"),
            ("top.gg", "top.gg"),
            ("smp searcher", "SMP Searcher"),
            ("planet minecraft", "Planet Minecraft"),
            ("friend", "friend"),
            ("youtube", "YouTube/Shorts"),
            ("tiktok", "TikTok"),
        ):
            if key in text:
                state.setdefault("join_sources", {})[str(message.author.id)] = label
                save()
                break

    @bot.listen("on_command_completion")
    async def on_played(ctx):
        if ctx.guild is None or ctx.author.bot or ctx.command is None:
            return
        if ctx.command.name in {"fish", "daily", "explore"}:
            if mark(ctx.author.id, "played"):
                await maybe_congratulate(ctx.author)

    # ===== WEEKLY SHIP'S LOG =====
    @tasks.loop(minutes=30)
    async def ship_log():
        now = datetime.now(timezone.utc)
        if now.weekday() != SHIP_LOG_WEEKDAY or now.hour != SHIP_LOG_HOUR_UTC:
            return
        today = now.date().isoformat()
        if state.get("last_ship_log") == today:
            return

        guild = bot.get_guild(cfg["guild_id"])
        if guild is None:
            return

        cutoff = now - timedelta(days=7)
        rows, authors, build_authors, total = [], {}, {}, 0
        for channel_id, label in (
            (BUILDS_CHANNEL_ID, "#builds"),
            (SCREENSHOTS_CHANNEL_ID, "#screenshots"),
        ):
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            count = 0
            try:
                async for message in channel.history(limit=400, after=cutoff):
                    if message.author.bot:
                        continue
                    count += 1
                    name = message.author.display_name
                    authors[name] = authors.get(name, 0) + 1
                    if channel_id == BUILDS_CHANNEL_ID:
                        build_authors[name] = build_authors.get(name, 0) + 1
            except (discord.Forbidden, discord.HTTPException):
                continue
            total += count
            rows.append(f"{label}: **{count}** post{'s' if count != 1 else ''}")

        # Record the attempt even on a quiet week, so it is not retried every
        # 30-minute tick.
        state["last_ship_log"] = today
        save()
        if total == 0:
            return

        top = sorted(authors.items(), key=lambda pair: -pair[1])[:3]
        embed = discord.Embed(
            title="📜 Ship's log — the week in the world",
            description="\n".join(rows),
            color=discord.Color.dark_teal(),
        )
        if top:
            embed.add_field(
                name="Most active",
                value="\n".join(f"**{name}** — {count}" for name, count in top),
                inline=False,
            )
        if build_authors:
            star = max(build_authors.items(), key=lambda pair: pair[1])[0]
            embed.add_field(
                name="Build of the week",
                value=f"**{star}** — post in #builds to take next week's spot.",
                inline=False,
            )
        if now.day <= 7:
            embed.add_field(
                name="Harbour meeting",
                value="Monthly, 20 minutes at spawn after the session: what changed, "
                      "what's next, and your questions.",
                inline=False,
            )
        embed.set_footer(text="Post in #builds or #screenshots to fill next week's log.")
        builds = guild.get_channel(BUILDS_CHANNEL_ID)
        if builds is not None:
            try:
                await builds.send(
                    "📸 **Build of the week is open.** Post a screenshot of what you're "
                    "building here — tonight's ship's log names one player and their build."
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
        channel = bot.get_channel(cfg["routine_channel_id"])
        if channel is None:
            return
        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

    return ship_log
