import asyncio
import logging
import os
import re
import sqlite3
import ssl
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

# aiohttp builds its TLS context at import time. Some macOS Python
# installations lack the usual OpenSSL certificate bundle.
if sys.platform == "darwin" and not ssl.get_default_verify_paths().cafile and Path("/etc/ssl/cert.pem").is_file():
    os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/cert.pem")

import discord as d
from discord.ext import tasks
from dotenv import load_dotenv

from agenda import monday, event, occurs, next_occurrence, clock_label, time_range, DAYS, LEVELS, Store, first_dates, parse_date, schedule, task, week
from grid import draw_grid, PAGE_SIZE

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("organizer")
NOTIFY_DESCRIPTION = "Set your public reminder mentions in this channel or turn them off"
HELP = ("**Calendar**  `/cal` · `/cadd` · `/cedit` · `/cdel` · `/cclear`\n"
        "**Tasks**  `/todo` · `/tadd` · `/tedit` · `/tdel` · `/done` · `/tclear`\n"
        "With `/cadd`, pick a date, then choose Once or Repeat weekly. Jump to a date with `/cal date:06/15`.\n"
        "🔴 High   🟡 Medium   🟢 Low  ·  Private by default. In servers, public:true shares one page of /cal or /todo without task descriptions.")
TITLES = {"c": "event", "t": "task"}


def personal_scope(interaction):
    # Reuse the original DM namespace across all servers.
    return (0, interaction.user.id)


def safe(text):
    return d.utils.escape_markdown(d.utils.escape_mentions(text))


def due_label(value, today):
    day = date.fromisoformat(value)
    return day.strftime("%m/%d" if day.year == today.year else "%m/%d/%Y")


def menu(options, default=None, multiple=False):
    return d.ui.Select(options=[d.SelectOption(label=label, value=value, default=value == default)
                                for value, label in options.items()],
                       max_values=len(options) if multiple else 1)


def time_menu():
    return menu({f"{h:02}:00": clock_label(f"{h:02}:00") for h in range(24)})


def minute_menu(side):
    return d.ui.Select(
        placeholder="On the hour",
        options=[d.SelectOption(label=f"{side} +{m} min", value=f"{side}:{m:02}") for m in range(5, 60, 5)],
        required=False, min_values=0, max_values=1,
    )


def selected_time(hour, minutes):
    for field in (hour, minutes):
        if len(field.values) > 1 or any(v not in {o.value for o in field.options} for v in field.values):
            raise ValueError("Choose one hour and at most one minute offset per time.")
    if not hour.values:
        raise ValueError("Choose both start and end hours.")
    return hour.values[0][:3] + (minutes.values[0][-2:] if minutes.values else "00")


class EntryForm(d.ui.Modal):
    def __init__(self, setup, *, first=None, weekly=False):
        super().__init__(title=f"Add {TITLES[setup.kind]} · {setup.name[:26]}", timeout=600)
        self.setup = setup
        self.first, self.weekly = first, weekly
        if setup.kind == "c":
            weekday = DAYS[first.weekday()]
            self.days = menu({x: x for x in (*DAYS, "All")},
                             default="All" if setup.all_days else weekday, multiple=True)
            frequency = "Weekly" if weekly else "Once"
            self.field(f"{frequency} · {first:%m/%d/%Y} · Days", self.days)
            self.children[0].description = f"{weekday} is selected. Add more days if needed."
            self.start = time_menu()
            self.end = time_menu()
            self.start_minutes = minute_menu("Start")
            self.end_minutes = minute_menu("End")
            self.field("Start time", self.start)
            self.field("Start minutes (optional)", self.start_minutes)
            self.field("End time", self.end)
            self.field("End minutes (optional)", self.end_minutes)
            self.event_priority = setup.priority
        else:
            self.description = d.ui.TextInput(style=d.TextStyle.paragraph, required=False, max_length=850)
            self.due = d.ui.TextInput(placeholder="MM/DD", required=False, max_length=10)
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
            today = interaction.client.today()
            anchor = today
            if setup.kind == "c":
                priority = self.event_priority
                start = selected_time(self.start, self.start_minutes)
                end = selected_time(self.end, self.end_minutes)
                anchor, fields = schedule(self.days.values, self.first.isoformat(), start, end, self.weekly, today)
            else:
                priority = self.priority.values[0]
                fields = task(self.description.value, self.due.value, today)
        except (ValueError, IndexError) as exc:
            await interaction.response.send_message(f"{exc} Reopen the form to try again.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with setup.lock:
            if setup.saved:
                await interaction.followup.send("Already saved.", ephemeral=True)
                return
            client = interaction.client
            setup.saved = await asyncio.to_thread(client.store.add, setup.scope, setup.kind,
                                                  setup.name, priority, anchor, fields)
        if setup.kind == "c":
            dates = first_dates(anchor, fields["days"])
            cmd = f"/cal date:{dates[0].isoformat()}"
            days = ", ".join(f"{DAYS[day.weekday()]} {day:%m/%d/%Y}" for day in dates)
            saved = f"{LEVELS[priority]} Saved **{safe(setup.name)}**"
            result = f"{saved} · {time_range(fields)}" + (" · Weekly" if fields["weekly"] else "")
            result += f"\n{days}\nJump to this date with `{cmd}`."
        else:
            saved = f"{LEVELS[priority]} Saved **{safe(setup.name)}**"
            result = saved + (f" · Due {due_label(fields['due'], today)}" if fields["due"] else "")
        await interaction.followup.send(result, ephemeral=True)
        if setup.prompt:
            setup.prompt.stop()
            try:
                await setup.prompt.origin.edit_original_response(content=f"{saved} · `{cmd}`", view=None)
            except d.HTTPException:
                pass

    async def on_error(self, interaction, error):
        LOG.error("Form failed", exc_info=error)
        await failure(interaction)


class Setup:
    def __init__(self, scope, kind, name, all_days=False):
        self.scope, self.kind, self.name = scope, kind, name
        self.all_days = all_days
        self.priority = "Medium"
        self.prompt = None
        self.saved = None
        self.lock = asyncio.Lock()

    async def interaction_check(self, interaction):
        if personal_scope(interaction) != self.scope:
            await interaction.response.send_message("Only the command author can use this form.", ephemeral=True)
            return False
        return True


class DateButton(d.ui.Button):
    def __init__(self, day, today):
        super().__init__(label=f"{day:%a %m/%d}", row=day.weekday() // 4,
                         style=d.ButtonStyle.primary if day == today else d.ButtonStyle.secondary)
        self.day = day

    async def callback(self, interaction):
        await self.view.show(interaction, self.day, selected=True)


class JumpToDate(d.ui.Modal):
    def __init__(self, picker):
        super().__init__(title="Jump to date", timeout=600)
        self.picker = picker
        self.when = d.ui.TextInput(placeholder="MM/DD or YYYY-MM-DD", max_length=10)
        self.add_item(d.ui.Label(text="First date", component=self.when,
                                 description="MM/DD uses the next matching date, including today."))

    async def on_submit(self, interaction):
        if not await self.picker.interaction_check(interaction):
            return
        try:
            day = event_date(self.when.value, interaction.client.today())
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.picker.show(interaction, day, selected=True)


def event_date(raw, today):
    day = parse_date(raw, today)
    if not 2 <= day.year <= 9998:
        raise ValueError("Choose a year between 0002 and 9998.")
    return day


class EventPicker(d.ui.View):
    def __init__(self, setup, origin, day, *, selected=False):
        super().__init__(timeout=600)
        self.setup, self.origin, self.day = setup, origin, day
        self.first = monday(day)
        name = safe(setup.name)
        if selected:
            for control in (self.previous, self.today, self.next_week, self.jump):
                self.remove_item(control)
            self.importance = menu({k: f"Importance · {v} {k}" for k, v in LEVELS.items()}, setup.priority)
            self.importance.row = 0
            self.importance.callback = self.set_priority
            self.add_item(self.importance)
            days = "All seven days" if setup.all_days else DAYS[day.weekday()]
            self.content = f"**{name}** · {day:%B %d, %Y}\n{days} selected. Should this repeat?"
        else:
            for control in (self.once, self.weekly, self.back):
                self.remove_item(control)
            last = self.first + timedelta(days=6)
            self.content = f"**{name}** · Choose the first date\n{self.first:%b %d, %Y} – {last:%b %d, %Y}"
            for offset in range(7):
                button = DateButton(self.first + timedelta(days=offset), origin.client.today())
                button.disabled = not 2 <= button.day.year <= 9998
                self.add_item(button)
            self.previous.disabled = (self.first - timedelta(days=1)).year < 2
            self.next_week.disabled = (last + timedelta(days=1)).year > 9998

    async def interaction_check(self, interaction):
        if not await self.setup.interaction_check(interaction):
            return False
        if self.setup.saved or self.is_finished() or self.setup.prompt is not self:
            await interaction.response.send_message("Use the latest picker or run `/cadd` again.", ephemeral=True)
            return False
        return True

    async def set_priority(self, interaction):
        values = interaction.data.get("values", [])
        if len(values) != 1 or values[0] not in LEVELS:
            await interaction.response.send_message("Choose one importance level.", ephemeral=True)
            return
        self.setup.priority = values[0]
        for option in self.importance.options:
            option.default = option.value == self.setup.priority
        await interaction.response.edit_message(view=self)

    async def show(self, interaction, day, *, selected=False):
        picker = EventPicker(self.setup, self.origin, day, selected=selected)
        await interaction.response.edit_message(content=picker.content, view=picker)
        self.setup.prompt = picker
        self.stop()

    @d.ui.button(label="Prev Week", row=2)
    async def previous(self, interaction, button):
        await self.show(interaction, self.first - timedelta(days=7))

    @d.ui.button(label="Today", row=2)
    async def today(self, interaction, button):
        await self.show(interaction, interaction.client.today(), selected=True)

    @d.ui.button(label="Next Week", row=2)
    async def next_week(self, interaction, button):
        await self.show(interaction, self.first + timedelta(days=7))

    @d.ui.button(label="Jump to date", row=2)
    async def jump(self, interaction, button):
        await interaction.response.send_modal(JumpToDate(self))

    @d.ui.button(row=1, label="Once", style=d.ButtonStyle.primary)
    async def once(self, interaction, button):
        await interaction.response.send_modal(EntryForm(self.setup, first=self.day))

    @d.ui.button(row=1, label="Repeat weekly", style=d.ButtonStyle.primary)
    async def weekly(self, interaction, button):
        await interaction.response.send_modal(EntryForm(self.setup, first=self.day, weekly=True))

    @d.ui.button(row=1, label="Change date")
    async def back(self, interaction, button):
        await self.show(interaction, self.day)

    async def on_timeout(self):
        if self.setup.prompt is self and not self.setup.saved:
            try:
                await self.origin.edit_original_response(content="Selection expired. Run `/cadd` again.", view=None)
            except d.HTTPException:
                pass


def calendar_view(owner, rows, today, target=None, page=0, shared=False):
    dates = week(rows, target or today)
    first, last = min(dates), max(dates)
    count = max(1, (max(map(len, dates.values())) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, count - 1)
    start = page * PAGE_SIZE
    view = d.ui.LayoutView(timeout=1)
    begin = first.strftime("%b %d" if first.year == last.year else "%b %d, %Y")
    title = f"### {begin} – {last:%b %d, %Y}"
    if count > 1:
        title += f" · Page {page+1}/{count}"
    view.add_item(d.ui.TextDisplay(title))
    alt = " | ".join(f"{DAYS[day.weekday()]} {day:%m/%d} " + ", ".join(
        f"{time_range(r)} {r['name']}" for r in items[start:start+PAGE_SIZE])
        for day, items in dates.items())
    gallery = d.ui.MediaGallery()
    gallery.add_item(media="attachment://week.png", description=alt[:1000])
    view.add_item(gallery)
    compact = []
    picture = draw_grid(dates, today, page, compact)
    if compact:
        notes = [f"{LEVELS[r['priority']]} {day:%a} {time_range(r)} · {safe(r['name'])}" for day, r in compact]
        view.add_item(d.ui.TextDisplay("\n".join(notes)[:3700]))
    view.add_item(d.ui.TextDisplay("-# W = weekly · /cadd · /cedit · /cdel"))
    if shared:
        return view, d.File(picture, filename="week.png")
    nav = d.ui.ActionRow()
    for label, offset, index in (("Prev Week", -7, 0), ("Refresh", 0, page), ("Next Week", 7, 0),
                                 ("More events", 0, (page+1) % count)):
        if label == "More events" and count == 1:
            continue
        value = first.toordinal() + offset
        if not 1 <= value <= date.max.toordinal()-6:
            continue
        nav.add_item(d.ui.Button(label=label, custom_id=f"week:{owner}:{value}:{index}:{label}"))
    view.add_item(nav)
    return view, d.File(picture, filename="week.png")


class EntryChoice(d.ui.View):
    """Disambiguate matching names before showing any edit or delete controls."""
    def __init__(self, scope, matches, action, target, offset=0):
        super().__init__(timeout=600)
        self.scope = scope
        choices = {str(r["id"]): r for r in matches[offset:offset+25]}
        options = []
        is_task = matches[0]["kind"] == "t"
        for number, r in choices.items():
            if is_task:
                due = r["due"] or "No due date"
                label = f"#{r['position']} · {due} · {r['priority']}"
                description = " ".join(r["description"].split())[:95] or "No description"
                options.append(d.SelectOption(label=label, description=description, value=number))
                continue
            dates = first_dates(date.fromisoformat(r["created"]), r["days"])
            label = f"{dates[0]:%m/%d/%Y} · {time_range(r)} · {r['priority']}"
            days = ", ".join(DAYS[i] for i in range(7) if r["days"] & (1 << i))
            options.append(d.SelectOption(label=label, description=days + (" · Weekly" if r["weekly"] else ""),
                                          value=number))
        select = d.ui.Select(placeholder="Choose a task" if is_task else "Choose a schedule", options=options)

        async def choose(interaction):
            row = choices.get(interaction.data["values"][0])
            if not row or self.is_finished():
                await interaction.response.send_message("Run the command again.", ephemeral=True)
                return
            if is_task:
                if action == "edit":
                    await interaction.response.send_modal(EditTask(scope, row))
                    return
                prompt = DeleteTask(scope, row)
            else:
                prompt = ScheduleAction(scope, row, action, target, interaction.client)
            await interaction.response.edit_message(content=prompt.summary, view=prompt)
            self.stop()

        select.callback = choose
        self.add_item(select)
        if len(matches) > 25:
            button = d.ui.Button(label="More tasks" if is_task else "More schedules")

            async def more(interaction):
                index = offset+25 if offset+25 < len(matches) else 0
                await interaction.response.edit_message(view=EntryChoice(scope, matches, action, target, index))
                self.stop()

            button.callback = more
            self.add_item(button)

    async def interaction_check(self, interaction):
        return await owns_entry(interaction, self.scope)


async def owns_entry(interaction, scope):
    if personal_scope(interaction) == scope:
        return True
    await interaction.response.send_message("Only the owner can change this entry.", ephemeral=True)
    return False


class EditTask(d.ui.Modal):
    def __init__(self, scope, row):
        super().__init__(title="Edit task", timeout=600)
        self.scope, self.row = scope, row
        self.name_field = d.ui.TextInput(default=row["name"], max_length=40)
        self.description = d.ui.TextInput(default=row["description"] or None, required=False,
                                          max_length=850, style=d.TextStyle.paragraph)
        self.due = d.ui.TextInput(default=row["due"], placeholder="MM/DD or YYYY-MM-DD",
                                  required=False, max_length=10)
        self.priority = menu({k: f"{v} {k}" for k, v in LEVELS.items()}, row["priority"])
        self.status = menu({"open": "Open", "checked": "Checked · remove on refresh"},
                           "checked" if row["checked"] else "open")
        for label, field in (("Title", self.name_field), ("Description", self.description),
                             ("Due date", self.due), ("Importance", self.priority), ("Status", self.status)):
            self.add_item(d.ui.Label(text=label, component=field))

    async def on_submit(self, interaction):
        if not await owns_entry(interaction, self.scope):
            return
        name = " ".join(self.name_field.value.split())
        if not name:
            await interaction.response.send_message("Enter a task title.", ephemeral=True)
            return
        try:
            fields = task(self.description.value, self.due.value, interaction.client.today())
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        checked = self.status.values == ["checked"]
        changes = name, self.priority.values[0], fields, checked
        changed = await asyncio.to_thread(interaction.client.store.change_task, self.scope, self.row, changes)
        if not changed:
            text = "Task changed or removed. Run `/tedit` again."
        else:
            text = f"Updated **{safe(name)}**. " + ("Checked tasks are removed on refresh." if checked else "Refresh your list.")
        await interaction.response.send_message(text, ephemeral=True)

    async def on_error(self, interaction, error):
        LOG.error("Task edit failed", exc_info=error)
        await failure(interaction)


class DeleteTask(d.ui.View):
    def __init__(self, scope, row):
        super().__init__(timeout=120)
        self.scope, self.row = scope, row
        due = row["due"] or "No due date"
        self.summary = f"Delete **#{row['position']} {safe(row['name'])}** · {due} · {row['priority']}?"

    async def interaction_check(self, interaction):
        return await owns_entry(interaction, self.scope)

    @d.ui.button(label="Delete task", style=d.ButtonStyle.danger)
    async def delete(self, interaction, button):
        changed = await asyncio.to_thread(interaction.client.store.change_task, self.scope, self.row)
        self.stop()
        text = "Deleted. Refresh your list." if changed else "Task changed or removed. Run `/tdel` again."
        await interaction.response.edit_message(content=text, view=None)

    @d.ui.button(label="Cancel")
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing deleted.", view=None)


class ScheduleAction(d.ui.View):
    def __init__(self, scope, row, action, target, client):
        super().__init__(timeout=600)
        self.scope, self.row = scope, row
        self.single = False
        self.target = target or next_occurrence(row, client.today(), client.current_time())
        multiple = row["weekly"] or row["days"].bit_count() > 1
        weekdays = ", ".join(day for i, day in enumerate(DAYS) if row["days"] & (1 << i))
        frequency = "Weekly" if row["weekly"] else "Once"
        self.summary = f"**{safe(row['name'])}** · {time_range(row)}\n{weekdays} · {frequency}"
        if self.target:
            self.summary += f"\n{'Selected' if target else 'Next'} occurrence · {self.target:%A, %m/%d/%Y}"
        elif multiple:
            self.summary += "\nNo upcoming occurrences."
        if action == "edit":
            self.remove_item(self.skip)
            self.remove_item(self.delete)
            if multiple and self.target:
                self.summary += "\nApply changes to all occurrences?"
                self.apply_all.options[1].label = f"No · only {self.target:%m/%d/%Y}"
            else:
                self.remove_item(self.apply_all)
        else:
            self.remove_item(self.apply_all)
            self.remove_item(self.edit)
            if not multiple or not self.target:
                self.remove_item(self.skip)
            self.delete.label = "Delete entire schedule" if multiple else "Delete event"

    async def interaction_check(self, interaction):
        return await owns_entry(interaction, self.scope)

    @d.ui.select(row=0, options=[
        d.SelectOption(label="Yes · all occurrences", value="all", default=True),
        d.SelectOption(label="No · one occurrence", value="one"),
    ])
    async def apply_all(self, interaction, select):
        self.single = interaction.data["values"][0] == "one"
        for option in select.options:
            option.default = (option.value == "one") == self.single
        await interaction.response.edit_message(view=self)

    @d.ui.button(label="Edit event", style=d.ButtonStyle.primary, row=1)
    async def edit(self, interaction, button):
        await interaction.response.send_modal(EditEvent(self, self.target if self.single else None))

    @d.ui.button(label="Delete next only", style=d.ButtonStyle.primary, row=1)
    async def skip(self, interaction, button):
        await self.remove_schedule(interaction, self.target)

    @d.ui.button(label="Delete entire schedule", style=d.ButtonStyle.danger, row=1)
    async def delete(self, interaction, button):
        await self.remove_schedule(interaction, None)

    async def remove_schedule(self, interaction, target):
        try:
            await asyncio.to_thread(interaction.client.store.change_event, self.scope, self.row, target)
            result = f"Removed only {target:%m/%d/%Y}." if target else "Removed the schedule."
            result += " Refresh your calendar."
        except ValueError as exc:
            result = str(exc)
        self.stop()
        await interaction.response.edit_message(content=result, view=None)

    @d.ui.button(label="Cancel", row=1)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", view=None)


class EditEvent(d.ui.Modal):
    def __init__(self, prompt, occurrence):
        super().__init__(title="Edit one occurrence" if occurrence else "Edit schedule", timeout=600)
        self.prompt = prompt
        self.occurrence = occurrence
        row = prompt.row
        self.anchor = occurrence or first_dates(date.fromisoformat(row["created"]), row["days"])[0]
        self.name_field = d.ui.TextInput(default=row["name"], max_length=40)
        self.when = d.ui.TextInput(default=self.anchor.isoformat(), max_length=10)
        self.add_item(d.ui.Label(text="Name", component=self.name_field))
        self.add_item(d.ui.Label(text="Date" if occurrence else "Start date · MM/DD or YYYY-MM-DD", component=self.when))
        if not occurrence:
            options = {s: s for s in (*DAYS, "All", "Repeat weekly")}
            self.days = menu(options, multiple=True)
            self.days.min_values = 0
            self.days.required = False
            for i, option in enumerate(self.days.options):
                option.default = bool(row["days"] & (1 << i)) if i < 7 else (i == 8 and bool(row["weekly"]))
            self.add_item(d.ui.Label(text="Days & recurrence", component=self.days,
                                     description="Clear weekdays to use the date above. Select Repeat weekly for a series."))
        self.hours = d.ui.TextInput(default=time_range(row), max_length=40)
        self.add_item(d.ui.Label(text="Start – end time", component=self.hours,
                                 description="Enter a range like 1:05 PM – 2:30 PM in five-minute increments."))
        self.priority = menu({k: f"{v} {k}" for k, v in LEVELS.items()}, row["priority"])
        self.add_item(d.ui.Label(text="Importance", component=self.priority))

    def replacement(self, today):
        row = self.prompt.row
        name = " ".join(self.name_field.value.split())
        if not name:
            raise ValueError("Enter an event name.")
        anchor = parse_date(self.when.value, today)
        if not date(2, 1, 1) <= anchor < date(9999, 1, 1):
            raise ValueError("Choose a year between 0002 and 9998.")
        times = re.split(r"[-–—]", self.hours.value)
        if len(times) != 2:
            raise ValueError("Enter a range like 1 PM – 2:30 PM.")
        start, end = (part.strip() for part in times)
        if row["end"] == "24:00" and end == "12 AM":
            end = "24:00"
        days, repeat = [], False
        if not self.occurrence:
            repeat = "Repeat weekly" in self.days.values
            days = [day for day in self.days.values if day != "Repeat weekly"]
            old_days = [d for i, d in enumerate(DAYS) if row["days"] & (1 << i)]
            if anchor != self.anchor and len(old_days) == 1 and days == old_days:
                days = []
            if row["weekly"] and not repeat and anchor == self.anchor and self.prompt.target:
                anchor = self.prompt.target
            if anchor == self.anchor and repeat == bool(row["weekly"]) and days == old_days:
                # Keep the original lower bound on an unchanged schedule.
                anchor = date.fromisoformat(row["created"])
        fields = event(days or [DAYS[anchor.weekday()]], start, end, repeat)
        if any(int(fields[k][-2:]) % 5 and fields[k] != row[k] for k in ("start", "end")):
            raise ValueError("Use five-minute increments.")
        return name, self.priority.values[0], anchor, fields

    async def on_submit(self, interaction):
        if not await owns_entry(interaction, self.prompt.scope):
            return
        try:
            changes = self.replacement(interaction.client.today())
            await asyncio.to_thread(interaction.client.store.change_event, self.prompt.scope,
                                    self.prompt.row, self.occurrence, changes)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        self.prompt.stop()
        name, priority, anchor, fields = changes
        result = f"{LEVELS[priority]} Updated **{safe(name)}** · {time_range(fields)}"
        result += f" · {anchor:%m/%d/%Y} only" if self.occurrence else " · Entire schedule"
        await interaction.response.edit_message(content=result + ". Refresh your calendar.", view=None)

    async def on_error(self, interaction, error):
        LOG.error("Edit failed", exc_info=error)
        await failure(interaction)


class ClearPrompt(d.ui.View):
    def __init__(self, scope, kind, rows):
        super().__init__(timeout=60)
        self.scope, self.kind = scope, kind
        self.through = max(r["id"] for r in rows)
        self.confirm.label = "Clear calendar" if kind == "c" else "Clear to-do list"

    async def interaction_check(self, interaction):
        if personal_scope(interaction) == self.scope and not self.is_finished():
            return True
        await interaction.response.send_message("Only the requester can confirm an active prompt.", ephemeral=True)
        return False

    @d.ui.button(style=d.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        count = await asyncio.to_thread(interaction.client.store.clear, self.scope, self.kind, self.through)
        noun = TITLES[self.kind] + ("" if count == 1 else "s")
        await interaction.response.edit_message(content=f"Removed {count} {noun}. Refresh to update.", view=None)

    @d.ui.button(label="Cancel")
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing cleared.", view=None)

    async def on_timeout(self):
        try:
            await self.message.edit(content="Confirmation expired. Nothing cleared.", view=None)
        except d.HTTPException:
            pass


def board(kind, owner, rows, today, page=0, shared=False):
    # Stable IDs are routed by on_interaction, including after a restart.
    view = d.ui.LayoutView(timeout=1)
    count = max(1, (len(rows) + 7) // 8)
    page = min(page, count - 1)
    noun = "task" if len(rows) == 1 else "tasks"
    hint = f"Shared snapshot · Page {page+1}/{count}" if shared else "Click a title for details. Refresh removes checked tasks."
    view.add_item(d.ui.TextDisplay(f"### To do · {len(rows)} {noun}\n-# {hint}"))
    if not rows:
        view.add_item(d.ui.TextDisplay("No open tasks. Try `/tadd name:Write report`."))
    for number, r in enumerate(rows[page*8:page*8+8], page*8+1):
        due = " · Due " + due_label(r["due"], today) if r["due"] else ""
        if shared:
            view.add_item(d.ui.TextDisplay(f"{LEVELS[r['priority']]} #{number}  {safe(r['name'])}{due}"))
            continue
        title = d.ui.Button(label=f"#{number}  {r['name']}{due}", emoji=LEVELS[r["priority"]],
                            custom_id=f"detail:{owner}:{r['id']}")
        checked = bool(r["checked"])
        toggle = d.ui.Button(emoji="✅" if checked else "⬜",
                             style=d.ButtonStyle.success if checked else d.ButtonStyle.secondary,
                             custom_id=f"{'undo' if checked else 'check'}:{owner}:{r['id']}:{page}:task")
        view.add_item(d.ui.ActionRow(title, toggle))
    if shared:
        return view
    nav = d.ui.ActionRow()
    for label, target in (("Previous", page-1), (f"Refresh · {page+1}/{count}", page), ("Next", page+1)):
        if 0 <= target < count:
            action = "refresh" if page == target else "t"
            nav.add_item(d.ui.Button(label=label, custom_id=f"{action}:{owner}:{target}"))
    view.add_item(nav)
    return view


async def failure(interaction):
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send("Something went wrong. Check your list before retrying.", ephemeral=True)


class PublicReminderPrompt(d.ui.View):
    def __init__(self, interaction, previous):
        super().__init__(timeout=60)
        self.owner = interaction.user.id
        self.guild = interaction.guild_id
        self.channel = interaction.channel_id
        self.previous = previous

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.owner and interaction.guild_id == self.guild
                and interaction.channel_id == self.channel and not self.is_finished()):
            return True
        await interaction.response.send_message("Run /notify to change your own settings.", ephemeral=True)
        return False

    @d.ui.button(label="I understand · Enable public alerts", style=d.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        try:
            await asyncio.to_thread(interaction.client.store.set_notifications, self.owner,
                                    self.guild, self.channel, "public", self.previous)
            text = "Public alerts enabled here. Use `/notify settings:private` to hide details or `off` to stop."
        except ValueError as exc:
            text = str(exc)
        await interaction.response.edit_message(content=text, view=None)

    @d.ui.button(label="Cancel")
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Reminder settings unchanged.", view=None)


def reminder_messages(owner, items, public):
    prefix = f"<@{owner}> "
    if not public:
        kinds = {item["kind"] for item in items}
        parts = []
        if "c" in kinds:
            parts.append("Upcoming event · `/cal`")
        if "t" in kinds:
            parts.append("Task due tomorrow · `/todo`")
        yield prefix + "  •  ".join(parts), items
        return

    lines, batch = [], []
    for item in items:
        day = date.fromisoformat(item["occurrence"])
        when = f"{day:%b %d} · {time_range(item)}" if item["kind"] == "c" else f"Due tomorrow · {day:%b %d}"
        line = f"{LEVELS[item['priority']]} **{safe(item['name'])}** · {when}"
        if len(prefix + "\n".join(lines + [line])) > 1900:
            yield prefix + "\n".join(lines), batch
            lines, batch = [], []
        lines.append(line)
        batch.append(item)
    if batch:
        yield prefix + "\n".join(lines), batch


class Organizer(d.Client):
    def __init__(self, store, *, server_commands=True, retention_days=7):
        intents = d.Intents.none()
        intents.guilds = server_commands
        super().__init__(intents=intents, allowed_mentions=d.AllowedMentions.none())
        self.store = store
        self.retention_days = retention_days
        self.last_cleanup = None
        self.displayed_tasks = {}

        contexts = d.app_commands.AppCommandContext(guild=server_commands, dm_channel=True, private_channel=False)
        self.tree = d.app_commands.CommandTree(self, allowed_contexts=contexts)

        @self.tree.command(description="Open the calendar event form")
        @d.app_commands.describe(name="Event name", date="Skip the date picker with MM/DD or YYYY-MM-DD.", all_days="Preselect all seven days")
        async def cadd(interaction: d.Interaction, name: d.app_commands.Range[str, 1, 40], date: str = "", all_days: bool = False):
            await self.open_entry(interaction, "c", name, date, all_days)

        @self.tree.command(description="Open the task form")
        @d.app_commands.describe(name="Task title")
        async def tadd(interaction: d.Interaction, name: d.app_commands.Range[str, 1, 40]):
            await self.open_entry(interaction, "t", name)

        @self.tree.command(description="Show the current or selected Monday–Sunday week")
        @d.app_commands.describe(date="Date in the week to show (MM/DD or YYYY-MM-DD)",
                                 public="Share this calendar page with everyone in the channel (default private)",
                                 page="Page to open or share (default 1)")
        async def cal(interaction: d.Interaction, date: str = "", public: bool = False,
                      page: d.app_commands.Range[int, 1] = 1):
            today = self.today()
            try:
                target = parse_date(date, today) if date else today
                if target.year == 9999:
                    raise ValueError("Choose a year before 9999.")
            except ValueError as exc:
                await interaction.response.send_message(str(exc), ephemeral=True)
                return
            server = interaction.guild_id is not None
            await interaction.response.defer(ephemeral=server and not public)
            scope = personal_scope(interaction)
            view, file = await self.render(scope, "c", today, page-1, target=target, shared=server and public)
            post = await interaction.edit_original_response(view=view, attachments=[file])
            if not server:
                await asyncio.to_thread(self.store.track, scope, interaction.channel_id, post.id, today)

        @self.tree.command(description="Show your task list and remove checked tasks")
        @d.app_commands.describe(public="Share titles, priority and due dates in this channel (default private)",
                                 page="Page to open or share (default 1)")
        async def todo(interaction: d.Interaction, public: bool = False, page: d.app_commands.Range[int, 1] = 1):
            server = interaction.guild_id is not None
            view = await self.render(personal_scope(interaction), "t", self.today(), page-1,
                                     refresh=True, shared=server and public)
            await interaction.response.send_message(view=view, ephemeral=server and not public)

        @self.tree.command(description="Delete a calendar event by its full name")
        @d.app_commands.describe(name="Type part of an event name to see matches")
        async def cdel(interaction: d.Interaction, name: d.app_commands.Range[str, 1, 40]):
            await self.find_event(interaction, name, "delete")

        @self.tree.command(description="Edit a schedule or just one occurrence")
        @d.app_commands.describe(name="Type part of an event name to see matches", occurrence="Optional existing date for a single edit. Defaults to the next occurrence.")
        async def cedit(interaction: d.Interaction, name: d.app_commands.Range[str, 1, 40], occurrence: str = ""):
            await self.find_event(interaction, name, "edit", occurrence)

        @self.tree.command(description="Delete a task by name or list number")
        @d.app_commands.describe(name="Type part of a task title to see matches", number="Alternative to name: current /todo number")
        async def tdel(interaction: d.Interaction, name: str = "", number: d.app_commands.Range[int, 1] = None):
            await self.find_task(interaction, name, number, "delete")

        @self.tree.command(description="Edit a task by name or list number")
        @d.app_commands.describe(name="Type part of a task title to see matches", number="Alternative to name: current /todo number")
        async def tedit(interaction: d.Interaction, name: str = "", number: d.app_commands.Range[int, 1] = None):
            await self.find_task(interaction, name, number, "edit")

        @cdel.autocomplete("name")
        @cedit.autocomplete("name")
        async def suggest_event(interaction: d.Interaction, current: str):
            return await suggestions(interaction, current, "c")

        @tdel.autocomplete("name")
        @tedit.autocomplete("name")
        async def suggest_task(interaction: d.Interaction, current: str):
            return await suggestions(interaction, current, "t")

        async def suggestions(interaction, current, kind):
            scope = personal_scope(interaction)
            query = " ".join(current.split()).casefold()
            rows = await asyncio.to_thread(self.store.entries, scope, kind)
            matches = {}
            for row in rows:
                key = row["name"].casefold()
                if query in key:
                    matches.setdefault(key, row["name"])
            ordered = sorted(matches, key=lambda key: (not key.startswith(query), key))
            return [d.app_commands.Choice(name=matches[key], value=matches[key]) for key in ordered[:25]]

        @self.tree.command(description="Clear your calendar after confirmation")
        async def cclear(interaction: d.Interaction):
            await self.clear_prompt(interaction, "c")

        @self.tree.command(description="Clear all tasks after confirmation")
        async def tclear(interaction: d.Interaction):
            await self.clear_prompt(interaction, "t")

        @self.tree.command(description="Complete a task by its number on /todo")
        async def done(interaction: d.Interaction, number: d.app_commands.Range[int, 1]):
            await self.find_task(interaction, "", number, "done")

        if server_commands:
            @self.tree.command(description=NOTIFY_DESCRIPTION)
            @d.app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
            @d.app_commands.describe(settings="Choose a priority, show details (public), hide details (private), or stop alerts (off)")
            async def notify(interaction: d.Interaction,
                             settings: Literal["high", "medium", "low", "all", "public", "private", "off"]):
                send = interaction.response.send_message
                if interaction.guild_id is None:
                    await send("Use /notify in a server.", ephemeral=True)
                    return
                if settings not in ("off", "private") and (not interaction.channel
                        or interaction.channel.type != d.ChannelType.text
                        or not interaction.app_permissions.view_channel or not interaction.app_permissions.send_messages):
                    await send("Choose a server text channel where I have View Channel and Send Messages.", ephemeral=True)
                    return
                if settings == "public":
                    previous = await asyncio.to_thread(self.store.notification_settings, interaction.user.id)
                    priority = previous["importance"] if previous else "all"
                    await send(f"**Reveal your {priority} reminders publicly in this channel?** "
                               "Everyone here will see your event and task titles, priorities, event times and due dates, "
                               "including items added in DMs. Task descriptions stay hidden. This replaces your previous "
                               "channel. Details stay public even if you change priorities or channels, until you "
                               "choose `private` or `off`. Confirm within 60 seconds.",
                               view=PublicReminderPrompt(interaction, previous), ephemeral=True)
                    return
                public = await asyncio.to_thread(self.store.set_notifications, interaction.user.id,
                                                 interaction.guild_id, interaction.channel_id, settings)
                if settings == "off":
                    await send("Your server reminders are off.", ephemeral=True)
                elif settings == "private":
                    await send("Details hidden. Active reminders still mention you in the channel.", ephemeral=True)
                else:
                    visibility = "Titles and times are public." if public else "Titles and times are hidden."
                    await send(f"**{settings.title()}** reminders enabled. I'll publicly mention you here "
                               "one hour before events and at 9 AM the day before tasks are due (bot local time). "
                               f"{visibility} This replaces your previous channel. Use `/notify settings:off` to stop.",
                               ephemeral=True)

        @self.tree.command(name="help", description="Show organizer commands and priority colors")
        async def show_help(interaction: d.Interaction):
            note = "\n`/notify` · Choose a priority, public details, private details, or off."
            await interaction.response.send_message(HELP + (note if interaction.guild_id else ""), ephemeral=True)

        @self.tree.error
        async def command_error(interaction, error):
            LOG.error("Slash command failed", exc_info=error)
            await failure(interaction)

    def current_time(self):
        return datetime.now().strftime("%H:%M")

    def today(self):
        return date.today()

    async def open_entry(self, interaction, kind, name, when="", all_days=False):
        if interaction.guild_id and not self.intents.guilds:
            await interaction.response.send_message("Use this command in a DM.", ephemeral=True)
            return
        name = " ".join(name.split())
        if not 1 <= len(name) <= 40:
            await interaction.response.send_message("Enter a name of 1–40 characters.", ephemeral=True)
            return
        setup = Setup(personal_scope(interaction), kind, name, all_days)
        if kind == "t":
            await interaction.response.send_modal(EntryForm(setup))
            return
        try:
            day = event_date(when, self.today()) if when else self.today()
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        setup.prompt = EventPicker(setup, interaction, day, selected=bool(when))
        await interaction.response.send_message(setup.prompt.content, view=setup.prompt, ephemeral=True)

    async def setup_hook(self):
        self.refresh.start()
        # Avoid deleting unrelated application commands on a shared bot.
        existing = await self.tree.fetch_commands()
        names = {cmd.name for cmd in self.tree.get_commands()}
        if not self.intents.guilds:
            for cmd in existing:
                if (cmd.type == d.AppCommandType.chat_input and cmd.name == "notify"
                        and cmd.description == NOTIFY_DESCRIPTION):
                    await cmd.delete()
        if all(cmd.type == d.AppCommandType.chat_input and cmd.name in names for cmd in existing):
            registered = await self.tree.sync()
        else:
            for cmd in self.tree.get_commands():
                await self.http.upsert_global_command(self.application_id, cmd.to_dict(self.tree))
            registered = await self.tree.fetch_commands()
        logging.getLogger("discord.client").info("Registered commands: %s", ", ".join(
            "/" + cmd.name for cmd in registered if cmd.name in names))
        if self.intents.guilds:
            self.reminders.start()

    async def close(self):
        self.reminders.cancel()
        self.refresh.cancel()
        await super().close()

    async def on_ready(self):
        LOG.info("Organizer connected as %s", self.user.id)

    async def render(self, scope, kind, today, page=0, target=None, refresh=False, shared=False):
        rows = await asyncio.to_thread(self.store.entries, scope, kind, refresh)
        if kind == "c":
            return await asyncio.to_thread(calendar_view, scope[1], rows, today, target, page, shared)
        self.displayed_tasks[scope] = [row["id"] for row in rows]
        return board(kind, scope[1], rows, today, page, shared)

    @tasks.loop(minutes=1)
    async def reminders(self):
        await self.wait_until_ready()
        try:
            groups = await asyncio.to_thread(self.store.pending_reminders, datetime.now())
        except (sqlite3.Error, ValueError):
            LOG.exception("Could not load reminders")
            return
        for (server, channel_id, owner), items in groups.items():
            channel = self.get_channel(channel_id)
            if not isinstance(channel, d.TextChannel) or channel.guild.id != server:
                continue
            try:
                member = channel.guild.get_member(owner) or await channel.guild.fetch_member(owner)
                if not channel.permissions_for(member).view_channel:
                    continue
                settings = await asyncio.to_thread(self.store.notification_settings, owner)
                if not settings or (settings["guild"], settings["channel"]) != (server, channel_id):
                    continue
                items = [item for item in items if settings["importance"] in ("all", item["priority"].lower())]
                if not items:
                    continue
                mentions = d.AllowedMentions.none()
                mentions.users = [member]
                for message, batch in reminder_messages(owner, items, settings["public"]):
                    await channel.send(message, allowed_mentions=mentions)
                    await asyncio.to_thread(self.store.mark_reminded, batch)
            except (d.HTTPException, sqlite3.Error):
                LOG.warning("Could not deliver or record reminder in channel %s", channel_id)

    @tasks.loop(minutes=5)
    async def refresh(self):
        await self.wait_until_ready()
        today = self.today()
        if self.retention_days >= 0 and self.last_cleanup != today:
            try:
                removed = await asyncio.to_thread(self.store.recycle_events, today, self.retention_days)
            except (sqlite3.Error, ValueError):
                LOG.exception("Event cleanup failed, retrying next cycle")
            else:
                self.last_cleanup = today
                LOG.info("Removed %d expired calendar schedules", removed)
        for row in await asyncio.to_thread(self.store.stale, today):
            try:
                channel = self.get_partial_messageable(row["channel"])
                post = channel.get_partial_message(row["message"])
                view, file = await self.render((row["guild"], row["owner"]), "c", today)
                await post.edit(view=view, attachments=[file])
                await asyncio.to_thread(self.store.update, post.id, today)
            except (d.NotFound, d.Forbidden):
                await asyncio.to_thread(self.store.update, row["message"])
            except d.HTTPException:
                LOG.warning("Calendar refresh failed, retrying next cycle")

    async def on_interaction(self, interaction):
        if interaction.type != d.InteractionType.component:
            return
        match = re.fullmatch(r"(detail|c|t|week|check|undo|refresh):(\d+):(\d+)(?::(\d+):.+)?", interaction.data.get("custom_id", ""))
        if not match:
            return
        kind, owner, value, page = match.groups()
        scope = personal_scope(interaction)
        # Never update a pre-migration public message with private agenda data.
        if int(owner) != scope[1] or (interaction.guild_id is not None and not interaction.message.flags.ephemeral):
            await interaction.response.send_message("Run your own /cal or /todo to use these controls.", ephemeral=True)
            return
        try:
            if kind in ("week", "c"):
                await interaction.response.defer()
                target = date.fromordinal(int(value)) if kind == "week" and int(value) else None
                view, file = await self.render(scope, "c", self.today(), int(page or 0), target)
                await interaction.edit_original_response(view=view, attachments=[file])
            elif kind in ("check", "undo", "refresh", "t"):
                if kind in ("check", "undo"):
                    await asyncio.to_thread(self.store.check_task, scope, int(value), kind == "check")
                    index = int(page or 0)
                else:
                    index = int(value)
                view = await self.render(scope, "t", self.today(), index, refresh=kind == "refresh")
                await interaction.response.edit_message(view=view)
            elif kind == "detail":
                rows = await asyncio.to_thread(self.store.entries, scope, "t")
                row = next((r for r in rows if r["id"] == int(value)), None)
                text = "This task is closed. Refresh the list."
                if row:
                    text = f"**{safe(row['name'])}**\n" + (safe(row["description"]) or "No description.")
                await interaction.response.send_message(text, ephemeral=True)
        except Exception:
            LOG.exception("List interaction failed")
            await failure(interaction)

    async def clear_prompt(self, interaction, kind):
        scope = personal_scope(interaction)
        send = interaction.response.send_message
        rows = await asyncio.to_thread(self.store.entries, scope, kind)
        if not rows:
            await send("Your calendar is empty." if kind == "c" else "Your to-do list is empty.", ephemeral=True)
            return
        prompt = ClearPrompt(scope, kind, rows)
        label = "calendar entries, including repeating events" if kind == "c" else "tasks, including checked tasks"
        await send(f"Permanently delete all {len(rows)} {label}? Confirm within 60 seconds.",
                                    view=prompt, ephemeral=True)
        prompt.message = await interaction.original_response()

    async def find_event(self, interaction, name, action, occurrence=""):
        scope = personal_scope(interaction)
        send = interaction.response.send_message
        try:
            target = parse_date(occurrence, self.today()) if occurrence else None
        except ValueError as exc:
            await send(str(exc), ephemeral=True)
            return
        rows = await asyncio.to_thread(self.store.entries, scope, "c")
        key = " ".join(name.split()).casefold()
        matches = [r for r in rows if r["name"].casefold() == key and (not target or occurs(r, target))]
        if not matches:
            await send("No matching event. Check the full name and date.", ephemeral=True)
        elif len(matches) > 1:
            await send(f"Multiple schedules for **{safe(matches[0]['name'])}**. Choose one.",
                       view=EntryChoice(scope, matches, action, target), ephemeral=True)
        else:
            prompt = ScheduleAction(scope, matches[0], action, target, self)
            await send(prompt.summary, view=prompt, ephemeral=True)

    async def find_task(self, interaction, name, number, action):
        scope = personal_scope(interaction)
        send = interaction.response.send_message
        key = " ".join(name.split()).casefold()
        if bool(key) == (number is not None):
            await send("Enter either a task name or a list number.", ephemeral=True)
            return
        rows = await asyncio.to_thread(self.store.entries, scope, "t")
        if number is not None:
            if not 1 <= number <= len(rows):
                await send("No task with that number. Check `/todo`.", ephemeral=True)
                return
            row = rows[number-1]
            shown = self.displayed_tasks.get(scope)
            if shown is not None and (number > len(shown) or shown[number-1] != row["id"]):
                await send("The task numbers changed. Run `/todo` and use the updated number.", ephemeral=True)
                return
            row = dict(row, position=number)
        else:
            matches = [dict(r, position=i) for i, r in enumerate(rows, 1) if r["name"].casefold() == key]
            if not matches:
                await send("No matching task. Select a suggested title or use the list number.", ephemeral=True)
                return
            if len(matches) > 1:
                await send(f"Multiple tasks named **{safe(matches[0]['name'])}**. Choose one.",
                           view=EntryChoice(scope, matches, action, None), ephemeral=True)
                return
            row = matches[0]
        if action == "edit":
            await interaction.response.send_modal(EditTask(scope, row))
        elif action == "delete":
            prompt = DeleteTask(scope, row)
            await send(prompt.summary, view=prompt, ephemeral=True)
        else:
            removed = await asyncio.to_thread(self.store.change_task, scope, row)
            await send(f"Completed **{safe(row['name'])}**. Refresh your list." if removed else "Task changed or removed.", ephemeral=True)


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN in .env first. See README.md.")
    servers = os.getenv("SERVER_COMMANDS", "true").lower() == "true"
    try:
        retention = int(os.getenv("EVENT_RETENTION_DAYS", "7"))
        if retention < -1:
            raise ValueError
    except ValueError:
        raise SystemExit("EVENT_RETENTION_DAYS must be -1 or a nonnegative integer.") from None
    Organizer(Store(ROOT / "agenda.sqlite3"), server_commands=servers, retention_days=retention).run(token)
