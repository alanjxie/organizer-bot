import asyncio
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord as d
from discord.ext import tasks
from dotenv import load_dotenv

from agenda import DAYS, LEVELS, Store, event, task, week

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("organizer")
HELP = ("**Calendar**  `!cal` · `!cadd Team practice` · `!cdel 12`\n"
        "**Tasks**  `!todo` · `!tadd Write report` · `!tdel 13` · `!done 13`\n"
        "🔴 High   🟡 Medium   🟢 Low  ·  Lists appear in this channel. Descriptions open privately.")
TITLES = {"c": "event", "t": "task"}


def safe(text):
    return d.utils.escape_markdown(d.utils.escape_mentions(text))


def menu(options, default=None, multiple=False):
    return d.ui.Select(options=[d.SelectOption(label=label, value=value, default=value == default)
                                for value, label in options.items()],
                       max_values=len(options) if multiple else 1)


class EntryForm(d.ui.Modal):
    def __init__(self, setup):
        super().__init__(title=f"Add {TITLES[setup.kind]} · {setup.name[:26]}", timeout=600)
        self.setup = setup
        if setup.kind == "c":
            self.days = menu({x: x for x in (*DAYS, "All")}, default="All" if setup.all_days else None,
                             multiple=True)
            self.start = d.ui.TextInput(placeholder="09:00 or 9 AM", max_length=12)
            self.end = d.ui.TextInput(placeholder="10:30 or 10:30 AM", max_length=12)
            self.repeat = menu({"no": "No · next occurrence", "yes": "Yes · every week"}, "no")
            self.field("Days · All includes weekends", self.days)
            self.field("Start time", self.start)
            self.field("End time", self.end)
            self.field("Repeat weekly?", self.repeat)
        else:
            self.description = d.ui.TextInput(style=d.TextStyle.paragraph, required=False, max_length=850)
            self.due = d.ui.TextInput(placeholder="YYYY-MM-DD", required=False, max_length=10)
            self.field("Description", self.description)
            self.field("Due date", self.due)
        self.priority = menu({k: f"{v} {k}" for k, v in LEVELS.items()}, "Medium")
        self.field("Importance", self.priority)

    def field(self, label, component):
        self.add_item(d.ui.Label(text=label, component=component))

    async def on_submit(self, interaction):
        setup = self.setup
        if not await setup.interaction_check(interaction):
            return
        try:
            fields = (event(self.days.values, self.start.value, self.end.value, self.repeat.values == ["yes"])
                      if setup.kind == "c" else task(self.description.value, self.due.value))
            priority = self.priority.values[0]
        except (ValueError, IndexError) as exc:
            await interaction.response.send_message(f"{exc} Reopen the form to try again.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with setup.lock:
            if setup.saved:
                await interaction.followup.send(f"Already saved as #{setup.saved}.", ephemeral=True)
                return
            client = interaction.client
            setup.saved = await asyncio.to_thread(client.store.add, setup.scope, setup.kind,
                                                  setup.name, priority, client.today(), fields)
        cmd = "!cal" if setup.kind == "c" else "!todo"
        result = f"{LEVELS[priority]} Saved **#{setup.saved}** · {safe(setup.name)} · View with `{cmd}`"
        if setup.kind == "c":
            days = ", ".join(day for i, day in enumerate(DAYS) if fields["days"] & (1 << i))
            result += f"\n{days} · {fields['start']}–{fields['end']}" + (" · Weekly" if fields["weekly"] else "")
        await interaction.followup.send(result, ephemeral=True)
        setup.stop()
        if interaction.message:
            try:
                await interaction.message.edit(content=f"Saved #{setup.saved} · Use `{cmd}` to view.", view=None)
            except d.HTTPException:
                pass

    async def on_error(self, interaction, error):
        LOG.error("Form failed", exc_info=error)
        await failure(interaction)


class Setup(d.ui.View):
    def __init__(self, scope, kind, name, all_days=False):
        super().__init__(timeout=600)
        self.scope, self.kind, self.name = scope, kind, name
        self.all_days = all_days
        self.saved = None
        self.lock = asyncio.Lock()
        self.open_form.label = "Set schedule" if kind == "c" else "Add details"

    async def interaction_check(self, interaction):
        if (interaction.guild_id, interaction.user.id) != self.scope:
            await interaction.response.send_message("Only the command author can use this form.", ephemeral=True)
            return False
        return True

    @d.ui.button(style=d.ButtonStyle.primary)
    async def open_form(self, interaction, button):
        await interaction.response.send_modal(EntryForm(self))

    async def on_timeout(self):
        try:
            if not self.saved:
                await self.message.edit(content=f"Form expired. Run `!{self.kind}add` with the name again.", view=None)
        except d.HTTPException:
            pass


def calendar_pages(rows, today, zone):
    dates = week(rows, today)
    first, last = min(dates), max(dates)
    title = f"### {first:%b %d} – {last:%b %d, %Y} · {zone}\n"
    pages = [title]
    for day, items in dates.items():
        heading = f"**{DAYS[day.weekday()]} {day:%m/%d}**" + (" · Today" if day == today else "")
        lines = [f"{LEVELS[r['priority']]} `{r['start']}–{r['end']}` {safe(r['name'])} "
                 f"· #{r['id']}" + (" ↻" if r["weekly"] else "") for r in items]
        for i, line in enumerate(lines or ["—"]):
            block = (heading + "\n" if not i else "") + line + "\n"
            if len(pages[-1]) + len(block) > 1800:
                pages.append(title + (heading + "\n" if i else ""))
            pages[-1] += block
    return pages


def board(kind, owner, rows, today, zone, page=0):
    # Stable IDs are routed by on_interaction, including after a restart.
    view = d.ui.LayoutView(timeout=1)
    if kind == "c":
        pages = calendar_pages(rows, today, zone)
        count = len(pages)
        page = min(page, count - 1)
        view.add_item(d.ui.TextDisplay(pages[page] + "-# ↻ Weekly · !cadd name · !cdel ID"))
    else:
        count = max(1, (len(rows) + 7) // 8)
        page = min(page, count - 1)
        view.add_item(d.ui.TextDisplay(f"### To do · {len(rows)}\n-# Select a task to read its details · !done ID"))
        if not rows:
            view.add_item(d.ui.TextDisplay("No open tasks. Try `!tadd Write report`."))
        for r in rows[page*8:page*8+8]:
            due = "Due " + r["due"] if r["due"] else "No due date"
            button = d.ui.Button(label=r["name"], custom_id=f"detail:{owner}:{r['id']}")
            view.add_item(d.ui.Section(f"{LEVELS[r['priority']]} **#{r['id']}** · {due}", accessory=button))
    nav = d.ui.ActionRow()
    for label, target in (("Previous", page-1), (f"Refresh · {page+1}/{count}", page), ("Next", page+1)):
        if 0 <= target < count:
            nav.add_item(d.ui.Button(label=label, custom_id=f"{kind}:{owner}:{target}"))
    view.add_item(nav)
    return view


async def failure(interaction):
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send("Something went wrong. Check your list before retrying.", ephemeral=True)


class Organizer(d.Client):
    def __init__(self, store, zone):
        intents = d.Intents.none()
        intents.guilds = intents.guild_messages = intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=d.AllowedMentions.none())
        self.store, self.zone = store, zone

    def today(self):
        return datetime.now(self.zone).date()

    async def setup_hook(self):
        self.refresh.start()

    async def close(self):
        self.refresh.cancel()
        await super().close()

    async def on_ready(self):
        LOG.info("Organizer connected as %s", self.user.id)

    async def render(self, scope, kind, today, page=0):
        rows = await asyncio.to_thread(self.store.entries, scope, kind)
        return board(kind, scope[1], rows, today, self.zone, page)

    @tasks.loop(minutes=5)
    async def refresh(self):
        await self.wait_until_ready()
        today = self.today()
        for row in await asyncio.to_thread(self.store.stale, today):
            try:
                channel = self.get_partial_messageable(row["channel"])
                post = channel.get_partial_message(row["message"])
                view = await self.render((row["guild"], row["owner"]), "c", today)
                await post.edit(view=view)
                await asyncio.to_thread(self.store.update, post.id, today)
            except (d.NotFound, d.Forbidden):
                await asyncio.to_thread(self.store.update, row["message"])
            except d.HTTPException:
                LOG.warning("Calendar refresh failed, retrying next cycle")

    async def on_interaction(self, interaction):
        if interaction.type != d.InteractionType.component:
            return
        match = re.fullmatch(r"(detail|c|t):(\d+):(\d+)", interaction.data.get("custom_id", ""))
        if not match:
            return
        kind, owner, value = match.groups()
        scope = interaction.guild_id, interaction.user.id
        if int(owner) != scope[1]:
            await interaction.response.send_message("Run your own !cal or !todo to use these controls.", ephemeral=True)
            return
        try:
            if kind == "detail":
                rows = await asyncio.to_thread(self.store.entries, scope, "t")
                row = next((r for r in rows if r["id"] == int(value)), None)
                text = "This task is closed. Refresh the list."
                if row:
                    text = f"**{safe(row['name'])}** · #{value}\n" + (safe(row["description"]) or "No description.")
                await interaction.response.send_message(text, ephemeral=True)
            else:
                await interaction.response.edit_message(view=await self.render(scope, kind, self.today(), int(value)))
        except Exception:
            LOG.exception("List interaction failed")
            await failure(interaction)

    async def on_message(self, msg):
        if msg.author.bot or not msg.guild or not msg.content.startswith("!"):
            return
        try:
            await self.command(msg)
        except d.Forbidden:
            LOG.warning("Missing channel permissions in %s", msg.channel.id)
        except Exception:
            LOG.exception("Command failed")
            await msg.channel.send("Couldn't finish. Check your list before retrying.")

    async def command(self, msg):
        cmd, *args = msg.content.split(maxsplit=1)
        cmd = cmd.lower()
        arg = " ".join(args[0].split()) if args else ""
        send = msg.channel.send
        scope = msg.guild.id, msg.author.id
        if cmd == "!help":
            await send(HELP)
        elif cmd in ("!cal", "!todo"):
            today = self.today()
            post = await send(view=await self.render(scope, cmd[1], today))
            if cmd == "!cal":
                await asyncio.to_thread(self.store.track, scope, msg.channel.id, post.id, today)
        elif cmd in ("!cadd", "!tadd"):
            all_days = cmd == "!cadd" and arg.split()[-1:] == ["--all"]
            if all_days:
                arg = arg[:-5].strip()
            if not 1 <= len(arg) <= 40:
                await send(f"Use `{cmd} name` with a name of 1–40 characters.")
                return
            setup = Setup(scope, cmd[1], arg, all_days)
            setup.message = await send(f"**{safe(arg)}** · {self.zone} · Open within 10 minutes", view=setup)
        elif cmd in ("!cdel", "!tdel", "!done"):
            kind = "c" if cmd == "!cdel" else "t"
            if not re.fullmatch(r"#?[0-9]{1,18}", arg):
                await send(f"Use `{cmd} 12` with the ID shown on your list.")
                return
            number = int(arg.lstrip("#"))
            removed = await asyncio.to_thread(self.store.remove, scope, kind, number)
            verb = "Completed" if cmd == "!done" else "Removed"
            await send(f"{verb} #{number}. Refresh your list." if removed else f"No open {TITLES[kind]} #{number} found.")


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN in .env first. See README.md.")
    try:
        zone = ZoneInfo(os.getenv("AGENDA_TIMEZONE", "America/Los_Angeles"))
    except (ZoneInfoNotFoundError, ValueError):
        raise SystemExit("Invalid AGENDA_TIMEZONE. Use an IANA zone like America/Los_Angeles.")
    Organizer(Store(ROOT / "agenda.sqlite3"), zone).run(token)
