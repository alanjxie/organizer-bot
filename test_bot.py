import asyncio
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

import discord as d

from agenda import DAYS, clock_label, Store, event, task, week, parse_time
from PIL import Image
from grid import BOTTOM, HEADER, GUTTER, COLUMN, draw_grid, week_bounds, time_y, lanes
from bot import Organizer, board, calendar_view

TODAY = date(2026, 12, 30)
SCOPE = (0, 2)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "test.db")
        self.client = Organizer(self.db)
        self.client.today = lambda: TODAY
        self.msg = Obj(author=Obj(id=2, bot=False), guild=Obj(id=1),
                       channel=Obj(id=3, send=AsyncMock(return_value=Obj(id=4, edit=AsyncMock(), flags=Obj(ephemeral=True)))))
        self.click = Obj(guild_id=1, user=self.msg.author, response=AsyncMock(),
                         message=self.msg.channel.send.return_value, client=self.client,
                         followup=AsyncMock(), type=d.InteractionType.component)

    async def command(self, content):
        name, _, arg = content[1:].partition(" ")
        self.click.channel_id = 3
        self.click.edit_original_response = AsyncMock(return_value=self.click.message)
        self.click.original_response = AsyncMock(return_value=self.click.message)
        args = [arg] if arg else []
        if name == "done":
            args = [int(arg)]
        elif name in ("tdel", "tedit") and arg.isdigit():
            args = ["", int(arg)]
        await self.client.tree.get_command(name).callback(self.click, *args)
        if name == "cal" and self.click.edit_original_response.called:
            return self.click.edit_original_response.call_args
        return self.click.response.send_message.call_args

    async def form(self, command, inputs, minutes=()):
        cmd, name = command[1:].split(" ", 1)
        args = [name]
        if cmd == "cadd":
            days, when, times, repeat, priority = inputs
            start, end = map(parse_time, times.split(" - "))
            args = [name.removesuffix(" --all"), when, name.endswith(" --all")]
        await self.client.tree.get_command(cmd).callback(self.click, *args)
        if cmd == "cadd":
            self.click.edit_original_response = AsyncMock()
            picker = self.click.response.send_message.call_args.kwargs["view"]
            if not when:
                first = TODAY
                if days and "All" not in days:
                    first += timedelta(days=(DAYS.index(days[0])-TODAY.weekday())%7)
                if first > picker.first + timedelta(days=6):
                    await picker.next_week.callback(self.click)
                    picker = picker.setup.prompt
                await self.select_day(picker, first)
            picker = picker.setup.prompt
            self.click.data = {"values": priority}
            await picker.importance.callback(self.click)
            await (picker.weekly if repeat == ["yes"] else picker.once).callback(self.click)
            inputs = [days or [DAYS[picker.day.weekday()]], [start],
                      [v for v in minutes if v.startswith("Start:")], [end],
                      [v for v in minutes if v.startswith("End:")]]
        modal = self.click.response.send_modal.call_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, inputs, strict=True):
            item = label["component"]
            item["values" if item["type"] == 3 else "value"] = value
        modal._refresh(self.click, components, {})
        return modal

    async def test_dm_restart(self):
        self.click.guild_id = None
        self.client = self.click.client = Organizer(self.db, server_commands=False)
        self.client.today = lambda: TODAY
        self.assertFalse(self.client.intents.dm_messages)
        self.assertFalse(self.client.intents.message_content)
        for cmd, values in [
            ("/cadd Read", [["All"], "", "9 AM - 10 AM", ["yes"], ["High"]]),
            ("/tadd Essay", ["private note", "", ["Low"]]),
        ]:
            modal = await self.form(cmd, values)
            await modal.on_submit(self.click)
        self.client = self.click.client = Organizer(Store(self.db.path), server_commands=False)
        self.client.today = lambda: TODAY
        for cmd, name in [("/cal", "Read"), ("/todo", "Essay")]:
            self.assertIn(name, str((await self.command(cmd)).kwargs["view"].to_components()))
        self.click.data = {"custom_id": "detail:2:2"}
        await self.client.on_interaction(self.click)
        self.assertIn("private note", self.click.response.send_message.call_args.args[0])
        self.assertTrue(self.db.entries(SCOPE, "t"))
        self.assertFalse(self.db.entries((0, 3), "c"))
        await self.command("/done 1")
        self.assertFalse(self.db.entries((0, 2), "t"))

    async def test_event_and_duplicate(self):
        modal = await self.form("/cadd Study group", [["All"], "", "9 AM - 10:00", ["yes"], ["High"]])
        await asyncio.gather(modal.on_submit(self.click), modal.on_submit(self.click))
        rows = Store(self.db.path).entries(SCOPE, "c")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Study group")
        self.assertEqual(rows[0]["priority"], "High")
        self.assertEqual(sum(map(len, week(rows, TODAY).values())), 5)
        self.assertEqual(sum(map(len, week(rows, TODAY + timedelta(days=7)).values())), 7)
        self.assertIn("9 AM–10 AM", str((await self.command("/cal")).kwargs["view"].to_components()))
        prompt = (await self.command("/cdel STUDY group")).kwargs["view"]
        await prompt.delete.callback(self.click)
        self.assertFalse(self.db.entries(SCOPE, "c"))

    async def test_all_option(self):
        modal = await self.form("/cadd Read --all", [["All"], "", "9 AM - 10 AM", ["no"], ["Low"]])
        self.assertEqual(modal.setup.name, "Read")
        self.assertTrue(next(o.default for o in modal.days.options if o.value == "All"))

    async def test_task_autocomplete_and_update(self):
        self.db.add(SCOPE, "t", "2035 Paper", "Medium", TODAY, task("draft", "01/05", TODAY))
        self.db.add(SCOPE, "t", "Course 2035", "Low", TODAY, task("", ""))
        self.db.add((0, 9), "t", "2035 Private", "Low", TODAY, task("", ""))
        self.db.add((1, 3), "t", "2035 Other", "Low", TODAY, task("", ""))
        self.db.add(SCOPE, "c", "2035 Event", "Low", TODAY, event(["All"], "10 AM", "11 AM", True))
        for name in ("tedit", "tdel"):
            cmd = self.client.tree.get_command(name)
            self.assertTrue(cmd.to_dict(self.client.tree)["options"][0]["autocomplete"])
            suggestions = await cmd._params["name"].autocomplete(self.click, "2035")
            self.assertEqual([o.value for o in suggestions], ["2035 Paper", "Course 2035"])
        await self.command("/tedit 2035 paper")
        modal = self.click.response.send_modal.call_args.args[0]
        self.assertEqual(modal.name_field.default, "2035 Paper")
        self.assertEqual(modal.description.default, "draft")
        self.assertEqual(modal.due.default, "2027-01-05")
        await self.submit_task_edit(modal, ["Final", "ready", "12/31", ["High"], ["open"]])
        row = Store(self.db.path).entries(SCOPE, "t")[0]
        self.assertEqual((row["name"], row["description"], row["due"], row["priority"]),
                         ("Final", "ready", "2026-12-31", "High"))
        await self.command("/tedit 1")
        modal = self.click.response.send_modal.call_args.args[0]
        await self.submit_task_edit(modal, ["Final", "", "", ["Low"], ["checked"]])
        row = self.db.entries(SCOPE,"t")[0]
        self.assertEqual((row["description"], row["due"], row["checked"]), ("", None, 1))

    async def submit_task_edit(self, modal, values):
        components = modal.to_dict()["components"]
        for field, value in zip(components, values, strict=True):
            item = field["component"]
            item["values" if item["type"] == 3 else "value"] = value
        modal._refresh(self.click, components, {})
        await modal.on_submit(self.click)

    async def test_duplicate_task_names(self):
        for description in ("first", "second"):
            self.db.add(SCOPE, "t", "Write", "High", TODAY, task(description, ""))
        for cmd in ("tedit", "tdel"):
            response = await self.command(f"/{cmd} Write")
            self.assertTrue(response.kwargs["ephemeral"])
            select = response.kwargs["view"].children[0]
            self.assertEqual(select.options[1].description, "second")
            self.click.data = {"values": [select.options[1].value]}
            await select.callback(self.click)
            if cmd == "tedit":
                self.assertEqual(self.click.response.send_modal.call_args.args[0].description.default, "second")
            else:
                prompt = self.click.response.edit_message.call_args.kwargs["view"]
                self.assertEqual(len(self.db.entries(SCOPE, "t")), 2)
                await prompt.delete.callback(self.click)
        self.assertEqual([r["description"] for r in self.db.entries(SCOPE,"t")], ["first"])

    async def test_stale_task_changes(self):
        number = self.db.add(SCOPE, "t", "Math", "Medium", TODAY, task("", ""))
        prompt = (await self.command("/tdel Math")).kwargs["view"]
        await self.command("/tedit Math")
        modal = self.click.response.send_modal.call_args.args[0]
        self.db.check_task(SCOPE, number, True)
        await self.submit_task_edit(modal, ["Stale", "", "", ["Low"], ["open"]])
        await prompt.delete.callback(self.click)
        row, = self.db.entries(SCOPE,"t")
        self.assertEqual((row["name"], row["checked"]), ("Math", 1))
        self.assertFalse(self.db.change_task((0,9),row))

    async def test_task(self):
        modal = await self.form("/tadd Task name", ["private", "01/01", ["Low"]])
        await modal.on_submit(self.click)
        result = str((await self.command("/todo")).kwargs["view"].to_components())
        self.assertIn("Task name", result)
        self.assertIn("01/01/2027", result)
        self.assertNotIn("private", result)
        self.click.data = {"custom_id": "detail:2:1"}
        await self.client.on_interaction(self.click)
        reply = self.click.response.send_message.call_args
        self.assertIn("private", reply.args[0])
        self.assertTrue(reply.kwargs["ephemeral"])
        self.click.user = Obj(id=10)
        await self.client.on_interaction(self.click)
        self.assertNotIn("private", self.click.response.send_message.call_args.args[0])
        await self.command("/done 1")
        self.assertTrue(self.db.entries(SCOPE, "t"))
        self.click.user = self.msg.author
        await self.command("/done 1")
        self.assertFalse(self.db.entries(SCOPE, "t"))

    async def test_scope(self):
        modal = await self.form("/tadd Task", ["", "", ["Medium"]])
        self.click.user = Obj(id=5)
        await modal.on_submit(self.click)
        self.assertFalse(self.db.entries(SCOPE, "t"))
        number = self.db.add(SCOPE, "t", "Task", "Low", TODAY, task("", ""))
        for scope in [(5, 2), (1, 5)]:
            self.assertFalse(self.db.remove(scope, "t", number))
        self.assertFalse(self.db.remove(SCOPE, "c", number))
        self.click.user = self.msg.author
        prompt = (await self.command("/tdel 1")).kwargs["view"]
        await prompt.delete.callback(self.click)
        self.assertFalse(self.db.entries(SCOPE, "t"))

    def test_once_and_sort(self):
        for start in ["14:00", "09:00"]:
            self.db.add(SCOPE, "c", start, "Medium", TODAY, event(["Monday", "Friday"], start, "17:00", False))
        rows = self.db.entries(SCOPE, "c")
        current = week(rows, TODAY)
        self.assertFalse(current[date(2026, 12, 28)])
        self.assertEqual(current[date(2027, 1, 1)][0]["start"], "09:00")
        following = week(rows, date(2027, 1, 4))
        self.assertEqual(sum(map(len, following.values())), 2)
        self.assertFalse(any(week(rows, date(2027, 1, 11)).values()))

    def test_cleanup_boundaries(self):
        for age in (40, 30, 8, 7, 1, 0, -1):
            day = TODAY - timedelta(days=age)
            self.db.add(SCOPE, "c", str(age), "Low", day,
                        event([DAYS[day.weekday()]], "9 AM", "10 AM", False))
        old = TODAY - timedelta(days=100)
        self.db.add(SCOPE, "c", "weekly", "Low", old, event(["All"], "9 AM", "10 AM", True))
        self.db.add(SCOPE, "t", "overdue", "Low", old, task("", old.isoformat()))
        self.assertEqual(self.db.recycle_events(TODAY, -1), 0)
        self.assertEqual(self.db.recycle_events(TODAY, 30), 1)
        self.assertEqual(self.db.recycle_events(TODAY, 7), 2)
        self.assertEqual(self.db.recycle_events(TODAY, 7), 0)
        self.assertEqual(self.db.recycle_events(TODAY, 0), 2)
        self.assertEqual({r["name"] for r in self.db.entries(SCOPE, "c")}, {"weekly", "0", "-1"})
        self.assertEqual(len(self.db.entries(SCOPE, "t")), 1)

    def test_cleanup_uses_last_unskipped_date(self):
        monday = TODAY - timedelta(days=2)
        for name in ("Keep", "Remove"):
            self.db.add(SCOPE, "c", name, "Low", monday,
                        event(["Monday", "Sunday"], "9 AM", "10 AM", False))
        sunday = monday + timedelta(days=6)
        self.db.change_event(SCOPE, self.db.entries(SCOPE, "c")[1], sunday)
        self.assertEqual(self.db.recycle_events(TODAY, 0), 1)
        self.assertEqual(self.db.entries(SCOPE, "c")[0]["name"], "Keep")
        self.assertEqual(self.db.recycle_events(sunday, 0), 0)
        self.assertEqual(self.db.recycle_events(sunday + timedelta(days=1), 0), 1)

    async def test_cleanup_startup_and_rollover(self):
        for age in (7, 8):
            day = TODAY - timedelta(days=age)
            self.db.add(SCOPE, "c", str(age), "Low", day,
                        event([DAYS[day.weekday()]], "9 AM", "10 AM", False))
        self.client.wait_until_ready = AsyncMock()
        self.db.recycle_events = Mock(wraps=self.db.recycle_events)
        await self.client.refresh()
        await self.client.refresh()
        self.db.recycle_events.assert_called_once_with(TODAY, 7)
        self.assertEqual([r["name"] for r in self.db.entries(SCOPE, "c")], ["7"])
        self.client.today = lambda: TODAY + timedelta(days=1)
        await self.client.refresh()
        self.assertFalse(self.db.entries(SCOPE, "c"))

    async def test_auto_update(self):
        self.click.guild_id = None
        await self.command("/cal")
        self.client.today = lambda: date(2027, 1, 4)
        self.client.wait_until_ready = AsyncMock()
        post = self.click.message
        self.client.get_partial_messageable = Mock(return_value=Obj(get_partial_message=lambda _: post))
        await self.client.refresh()
        self.assertIn("Jan 04", str(post.edit.call_args.kwargs["view"].to_components()))
        self.assertFalse(self.db.stale(self.client.today()))
        self.client.today = lambda: date(2027, 1, 5)
        post.edit.side_effect = d.NotFound(Obj(status=404, reason="Gone"), "Gone")
        await self.client.refresh()
        self.assertFalse(self.db.stale(TODAY))

    async def test_errors(self):
        self.assertIn("name", (await self.command("/tadd   ")).args[0])
        self.assertIn("number", (await self.command("/tdel 99")).args[0])
        self.assertIn("date", (await self.command("/cal 02/31")).args[0])
        self.assertIn("/tclear", (await self.command("/help")).args[0])

    async def test_private_across_servers_and_dms(self):
        for cmd in self.client.tree.get_commands():
            self.assertEqual(cmd.to_dict(self.client.tree)["contexts"], [0] if cmd.name == "notify" else [0, 1])
        self.click.guild_id = None
        modal = await self.form("/tadd Essay", ["secret note", "", ["Low"]])
        await modal.on_submit(self.click)
        for guild in (1, 99):
            self.click.guild_id = guild
            reply = await self.command("/todo")
            self.assertTrue(reply.kwargs["ephemeral"])
            self.assertIn("Essay", str(reply.kwargs["view"].to_components()))
            await self.command("/cal")
            self.click.response.defer.assert_awaited_with(ephemeral=True)
        self.click.user = Obj(id=3)
        self.assertNotIn("Essay", str((await self.command("/todo")).kwargs["view"].to_components()))
        self.click.user = self.msg.author
        self.assertTrue((await self.command("/done 1")).kwargs["ephemeral"])
        self.assertTrue((await self.command("/tclear")).kwargs["ephemeral"])
        self.click.guild_id = None
        self.assertNotIn("Essay", str((await self.command("/todo")).kwargs["view"].to_components()))

    async def test_public_snapshots(self):
        self.db.add(SCOPE, "t", "Essay", "High", TODAY, task("secret note", ""))
        await self.client.tree.get_command("todo").callback(self.click, public=True)
        reply = self.click.response.send_message.call_args.kwargs
        self.assertFalse(reply["ephemeral"])
        components = str(reply["view"].to_components())
        self.assertIn("Essay", components)
        self.assertNotIn("secret note", components)
        self.assertNotIn("custom_id", components)
        await self.command("/cal")
        await self.client.tree.get_command("cal").callback(self.click, public=True)
        self.click.response.defer.assert_awaited_with(ephemeral=False)
        view = self.click.edit_original_response.call_args.kwargs["view"]
        self.assertNotIn("custom_id", str(view.to_components()))
        self.assertFalse(self.db.stale(date(2027, 1, 4)))
        self.click.message.flags.ephemeral = False
        self.click.data = {"custom_id": "check:2:1:0:task"}
        await self.client.on_interaction(self.click)
        self.click.response.edit_message.assert_not_awaited()
        self.assertTrue(self.click.response.send_message.call_args.kwargs["ephemeral"])
        self.assertFalse(self.db.entries(SCOPE, "t")[0]["checked"])

    def test_migrate_old_server_entries(self):
        self.db.add((5, 2), "t", "Essay", "High", TODAY, task("", ""))
        self.db.track((5, 2), 3, 4, TODAY)
        self.db.track(SCOPE, 6, 7, TODAY)
        db = Store(self.db.path)
        self.assertEqual([r["name"] for r in db.entries(SCOPE, "t")], ["Essay"])
        self.assertEqual([r["message"] for r in db.stale(date(2027, 1, 4))], [7])

    async def test_notify_settings(self):
        self.click.channel = Obj(type=d.ChannelType.text)
        self.click.app_permissions = Obj(view_channel=True, send_messages=False)
        now = datetime(2026, 12, 30, 9)
        for priority in ("High", "Medium", "Low"):
            self.db.add(SCOPE, "t", priority, priority, TODAY, task("", "12/31", TODAY))
        self.assertTrue((await self.command("/notify all")).kwargs["ephemeral"])
        self.assertFalse(self.db.pending_reminders(now))
        self.click.app_permissions.send_messages = True
        for priority, number in (("high", 1), ("medium", 2), ("low", 3)):
            self.assertTrue((await self.command("/notify " + priority)).kwargs["ephemeral"])
            rows = self.db.pending_reminders(now)[1, 3, 2]
            self.assertEqual([row["id"] for row in rows], [number])
        self.click.guild_id = 4
        await self.command("/notify all")
        groups = Store(self.db.path).pending_reminders(now)
        self.assertEqual(list(groups), [(4, 3, 2)])
        self.assertEqual(len(groups[4, 3, 2]), 3)
        await self.command("/notify off")
        self.click.guild_id = None
        await self.command("/notify all")
        self.assertFalse(self.db.pending_reminders(now))

    def test_midnight_and_weekly_reminders(self):
        self.db.set_notifications(2, 1, 3, "all")
        self.db.add(SCOPE, "c", "Late", "High", TODAY, event(["Thursday"], "00:15", "01:00", True))
        self.assertFalse(self.db.pending_reminders(datetime(2026, 12, 30, 23, 14)))
        items = self.db.pending_reminders(datetime(2026, 12, 30, 23, 15))[1, 3, 2]
        self.assertEqual([row["occurrence"] for row in items], ["2026-12-31"])
        self.assertFalse(self.db.pending_reminders(datetime(2026, 12, 31, 0, 15)))
        self.db.mark_reminded(items)
        self.assertFalse(Store(self.db.path).pending_reminders(datetime(2026, 12, 31, 0, 5)))
        self.assertTrue(self.db.pending_reminders(datetime(2027, 1, 6, 23, 15)))
        self.db.change_event(SCOPE, self.db.entries(SCOPE, "c")[0], date(2027, 1, 7))
        self.assertFalse(self.db.pending_reminders(datetime(2027, 1, 6, 23, 15)))

    async def test_public_ping_privacy_and_retry(self):
        self.db.set_notifications(2, 1, 3, "all")
        self.db.add(SCOPE, "c", "Private", "High", TODAY, event(["Wednesday"], "10:00", "11:00", False))
        for due in ("12/31", "12/31", "", "12/30"):
            self.db.add(SCOPE, "t", "Secret", "High", TODAY, task("personal", due, TODAY))
        self.db.check_task(SCOPE, 3, True)
        self.assertFalse(self.db.pending_reminders(datetime(2026, 12, 30, 8, 59)))
        now = datetime(2026, 12, 30, 9)
        self.assertEqual(len(self.db.pending_reminders(now)[1, 3, 2]), 2)
        channel = Mock(spec=d.TextChannel)
        channel.guild.id = 1
        channel.guild.get_member.return_value = Obj(id=2)
        channel.permissions_for.return_value.view_channel = True
        channel.send = AsyncMock(side_effect=[d.Forbidden(Obj(status=403, reason="Denied"), "Denied"), None])
        self.client.get_channel = Mock(return_value=channel)
        self.client.wait_until_ready = AsyncMock()
        with patch("bot.datetime") as clock:
            clock.now.return_value = now
            with self.assertLogs("organizer", level="WARNING"):
                await self.client.reminders()
            await self.client.reminders()
            await self.client.reminders()
        self.assertEqual(channel.send.await_count, 2)
        call = channel.send.call_args
        self.assertEqual(call.args[0], "<@2> Upcoming event · `/cal`  •  Task due tomorrow · `/todo`")
        self.assertEqual(call.kwargs["allowed_mentions"].to_dict(), {"users": [2], "parse": []})
        self.assertFalse(Store(self.db.path).pending_reminders(now))

    async def test_public_reminder_settings(self):
        option = self.client.tree.get_command("notify").to_dict(self.client.tree)["options"][0]
        self.assertEqual(option["name"], "settings")
        self.click.channel = Obj(type=d.ChannelType.text)
        self.click.app_permissions = Obj(view_channel=True, send_messages=True)
        reply = await self.command("/notify public")
        self.assertTrue(reply.kwargs["ephemeral"])
        self.assertIn("Everyone here", reply.args[0])
        self.assertIsNone(self.db.notification_settings(2))
        prompt = reply.kwargs["view"]
        self.click.user = Obj(id=5)
        self.assertFalse(await prompt.interaction_check(self.click))
        self.click.user = self.msg.author
        await prompt.cancel.callback(self.click)
        self.assertIsNone(self.db.notification_settings(2))
        await self.command("/notify high")
        prompt = (await self.command("/notify public")).kwargs["view"]
        self.assertTrue(await prompt.interaction_check(self.click))
        await prompt.confirm.callback(self.click)
        self.assertEqual(self.db.notification_settings(2)["importance"], "high")
        await self.command("/notify low")
        self.assertTrue(Store(self.db.path).notification_settings(2)["public"])
        await self.command("/notify private")
        self.assertFalse(self.db.notification_settings(2)["public"])
        self.assertEqual(self.db.notification_settings(2)["importance"], "low")
        prompt = (await self.command("/notify public")).kwargs["view"]
        await self.command("/notify off")
        await prompt.confirm.callback(self.click)
        self.assertIsNone(self.db.notification_settings(2))

    async def test_detailed_reminders(self):
        self.click.channel = Obj(type=d.ChannelType.text)
        self.click.app_permissions = Obj(view_channel=True, send_messages=True)
        prompt = (await self.command("/notify public")).kwargs["view"]
        await prompt.confirm.callback(self.click)
        self.assertEqual(self.db.notification_settings(2)["importance"], "all")
        self.db.add(SCOPE, "c", "Lecture", "High", TODAY, event(["Wednesday"], "10:00", "11:00", True))
        self.db.add(SCOPE, "t", "Essay", "Low", TODAY, task("hidden notes", "12/31", TODAY))
        channel = Mock(spec=d.TextChannel)
        channel.guild.id = 1
        channel.guild.get_member.return_value = Obj(id=2)
        channel.permissions_for.return_value.view_channel = True
        channel.send = AsyncMock()
        self.client.get_channel = Mock(return_value=channel)
        self.client.wait_until_ready = AsyncMock()
        with patch("bot.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 30, 9)
            await self.client.reminders()
            message = channel.send.call_args.args[0]
            for text in ("<@2>", "Lecture", "10 AM", "Essay", "Dec 31", "🔴", "🟢"):
                self.assertIn(text, message)
            self.assertNotIn("hidden notes", message)
            clock.now.return_value = datetime(2027, 1, 6, 9)
            await self.client.reminders()
            self.assertIn("Lecture", channel.send.call_args.args[0])
            await self.command("/notify private")
            clock.now.return_value = datetime(2027, 1, 13, 9)
            await self.client.reminders()
            self.assertEqual(channel.send.call_args.args[0], "<@2> Upcoming event · `/cal`")

    async def test_registration(self):
        client = Organizer(self.db, server_commands=False)
        commands = client.tree.get_commands()
        self.assertEqual({c.name for c in commands}, set("help cal cadd cedit cdel cclear todo tadd tedit tdel tclear done".split()))
        for c in commands:
            self.assertEqual(c.to_dict(client.tree)["contexts"], [1])
        client.tree.fetch_commands = AsyncMock(return_value=[])
        client.tree.sync = AsyncMock(return_value=commands)
        client.refresh = Mock()
        await client.setup_hook()
        client.tree.sync.assert_awaited_once()

    def test_validation(self):
        for start in ("18:00", "25:00", "noon"):
            with self.assertRaises(ValueError):
                event(["Friday"], start, "17:00", False)
        with self.assertRaises(ValueError):
            task("", "2027-02-29")

    async def test_date_and_navigation(self):
        modal = await self.form("/cadd Practice", [[], "01/04", "9 AM - 10 AM", ["no"], ["High"]])
        await modal.on_submit(self.click)
        self.assertIn("Monday 01/04/2027", self.click.followup.send.call_args.args[0])
        self.assertIn("Practice", str((await self.command("/cal 01/04")).kwargs["view"].to_components()))
        current = (await self.command("/cal")).kwargs["view"].to_components()
        self.assertEqual(len(current), 4)
        self.assertEqual([b["label"] for b in current[-1]["components"]], ["Prev Week", "Refresh", "Next Week"])
        self.assertIn("Dec 28, 2026 – Jan 03, 2027", current[0]["content"])
        self.assertNotIn("Practice", str(current))
        for label, expected in [("Next Week", "Jan 04 – Jan 10, 2027"), ("Refresh", "Jan 04 – Jan 10, 2027"),
                                ("Prev Week", "Dec 28, 2026 – Jan 03, 2027")]:
            button = next(b for b in current[-1]["components"] if b["label"] == label)
            self.click.data = {"custom_id": button["custom_id"]}
            self.click.edit_original_response = AsyncMock()
            await self.client.on_interaction(self.click)
            current = self.click.edit_original_response.call_args.kwargs["view"].to_components()
            self.assertIn(expected, current[0]["content"])
            self.assertEqual("Practice" in str(current), label != "Prev Week")

    def test_week_window(self):
        for repeating in (True, False):
            self.db.add(SCOPE, "c", "Class", "High", TODAY, event(["Sunday"], "09:00", "10:00", repeating))
        rows = self.db.entries(SCOPE, "c")
        window = week(rows, TODAY)
        self.assertEqual(len(window), 7)
        self.assertEqual(min(window), date(2026, 12, 28))
        self.assertEqual(max(window), date(2027, 1, 3))
        self.assertEqual([len(week(rows, TODAY + timedelta(weeks=i))[date(2027, 1, 3) + timedelta(weeks=i)]) for i in range(4)], [2, 1, 1, 1])
        self.assertEqual(window, week(rows, date(2027, 1, 3)))
        self.assertEqual(min(week(rows, date(2027, 1, 4))), date(2027, 1, 4))

    async def test_monday_from_wednesday(self):
        modal = await self.form("/cadd Lab", [["Monday"], "", "9 AM - 10 AM", ["no"], ["High"]])
        await modal.on_submit(self.click)
        self.assertIn("Monday 01/04/2027", self.click.followup.send.call_args.args[0])
        modal = await self.form("/cadd Past", [["Monday"], "2026-12-28", "9 AM - 10 AM", ["no"], ["High"]])
        await modal.on_submit(self.click)
        self.assertIn("Past", str((await self.command("/cal")).kwargs["view"].to_components()))
        modal = await self.form("/cadd Wrong", [["Monday"], "2026-12-30", "9 AM - 10 AM", ["no"], ["High"]])
        await modal.on_submit(self.click)
        self.assertIn("Wednesday", self.click.response.send_message.call_args.args[0])

    async def test_duplicate_names(self):
        for start in ("09:00", "11:00"):
            self.db.add(SCOPE, "c", "Run", "Low", TODAY, event(["Monday"], start, "12:00", True))
        choices = (await self.command("/cdel run")).kwargs["view"]
        self.assertEqual(len(self.db.entries(SCOPE, "c")), 2)
        select = choices.children[0]
        self.click.data = {"values": [select.options[1].value]}
        await select.callback(self.click)
        prompt = self.click.response.edit_message.call_args.kwargs["view"]
        await prompt.delete.callback(self.click)
        self.assertEqual([r["start"] for r in self.db.entries(SCOPE, "c")], ["09:00"])

    async def test_skip_one(self):
        self.db.add(SCOPE, "c", "Class", "High", TODAY, event(["Wednesday", "Friday"], "09:00", "10:00", True))
        self.client.current_time = lambda: "10:30"
        view = (await self.command("/cdel class")).kwargs["view"]
        self.assertEqual(view.target, date(2027, 1, 1))
        await view.skip.callback(self.click)
        rows = Store(self.db.path).entries(SCOPE, "c")
        dates = week(rows, TODAY)
        self.assertFalse(dates[date(2027, 1, 1)])
        self.assertTrue(dates[TODAY])
        self.assertTrue(week(rows, date(2027, 1, 8))[date(2027, 1, 8)])
        again = (await self.command("/cdel Class")).kwargs["view"]
        self.assertEqual(again.target, date(2027, 1, 6))
        await view.skip.callback(self.click)
        self.assertEqual(self.db.entries(SCOPE, "c")[0]["skipped"], ["2027-01-01"])
        await again.delete.callback(self.click)
        self.assertFalse(self.db.entries(SCOPE, "c"))

    async def edit_values(self, view, values):
        await view.edit.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, values, strict=True):
            item = label["component"]
            item["values" if item["type"] == 3 else "value"] = value
        modal._refresh(self.click, components, {})
        await modal.on_submit(self.click)
        return modal

    async def test_edit_and_delete_autocomplete(self):
        cmd = self.client.tree.get_command("cedit")
        self.assertTrue(cmd.to_dict(self.client.tree)["options"][0]["autocomplete"])
        suggest = cmd._params["name"].autocomplete
        fields = event(["Monday"], "9 AM", "10 AM", True)
        for name in ("Course 2035", "2035 Class", "2035 class", "Lab"):
            self.db.add(SCOPE, "c", name, "High", TODAY, fields)
        for other in [(0, 9), (1, 3), (2, 2)]:
            self.db.add(other, "c", "2035 Private", "High", TODAY, fields)
        self.db.add(SCOPE, "t", "2035 Task", "Low", TODAY, task("", ""))
        choices = await suggest(self.click, "2035")
        self.assertEqual([item.value for item in choices], ["2035 Class", "Course 2035"])
        delete = self.client.tree.get_command("cdel")
        self.assertTrue(delete.to_dict(self.client.tree)["options"][0]["autocomplete"])
        suggestions = await delete._params["name"].autocomplete(self.click, "2035")
        self.assertEqual([item.value for item in suggestions], ["2035 Class", "Course 2035"])
        await delete.callback(self.click, suggestions[1].value)
        self.assertIn("Course 2035", self.click.response.send_message.call_args.args[0])
        self.assertEqual(len(self.db.entries(SCOPE, "c")), 4)
        self.assertEqual([item.name for item in await suggest(self.click, "COUR")], ["Course 2035"])
        self.assertEqual(await suggest(self.click, "missing"), [])
        await cmd.callback(self.click, choices[0].value)
        self.assertIn("Multiple schedules", self.click.response.send_message.call_args.args[0])
        for i in range(26):
            self.db.add(SCOPE, "c", f"Example {i}", "Low", TODAY, fields)
        self.assertEqual(len(await suggest(self.click, "")), 25)

    async def test_edit_full(self):
        self.db.add(SCOPE, "c", "Class", "High", TODAY, event(["Monday"], "09:00", "10:00", True))
        view = (await self.command("/cedit class")).kwargs["view"]
        self.assertTrue(view.apply_all.options[0].default)
        await self.edit_values(view, ["Workshop", "01/07", ["Thursday", "Friday", "Repeat weekly"],
                                      "1:05 PM - 3:10 PM", ["Medium"]])
        row, = self.db.entries(SCOPE, "c")
        self.assertEqual((row["name"], row["created"], row["days"], row["weekly"], row["start"], row["end"], row["priority"]),
                         ("Workshop","2027-01-07",24,1,"13:05","15:10","Medium"))
        self.assertTrue(week([row],date(2027,1,15))[date(2027,1,15)])

    async def test_edit_one(self):
        self.db.add(SCOPE, "c", "Class", "High", TODAY, event(["Monday"], "09:00", "10:00", True))
        await self.client.tree.get_command("cedit").callback(self.click, "Class", "01/11")
        view = self.click.response.send_message.call_args.kwargs["view"]
        self.click.data = {"values":["one"]}
        await view.apply_all.callback(self.click)
        await self.edit_values(view, ["Special", "01/12", "9 AM – 10:15 AM", ["Low"]])
        rows = Store(self.db.path).entries(SCOPE, "c")
        dates = {d: events for i in (1, 2, 3) for d, events in week(rows, TODAY + timedelta(weeks=i)).items()}
        self.assertEqual(dates[date(2027,1,4)][0]["name"], "Class")
        self.assertFalse(dates[date(2027,1,11)])
        self.assertEqual(dates[date(2027,1,12)][0]["name"], "Special")
        self.assertFalse(dates[date(2027,1,19)])
        self.assertEqual(dates[date(2027,1,18)][0]["name"], "Class")
        fresh = (await self.command("/cedit Class")).kwargs["view"]
        self.assertTrue(fresh.apply_all.options[0].default)

    async def test_invalid_or_stale_edit(self):
        self.db.add(SCOPE, "c", "Class", "High", TODAY, event(["Monday"], "09:00", "10:00", True))
        view = (await self.command("/cedit Class")).kwargs["view"]
        await self.edit_values(view, ["Class", "01/04", ["Monday"], "9 AM - 8 AM", ["Low"]])
        self.assertEqual(self.db.entries(SCOPE, "c")[0]["priority"], "High")
        with self.assertRaises(ValueError):
            self.db.change_event((1,3), view.row)
        self.db.change_event(SCOPE, view.row, view.target)
        await self.edit_values(view, ["Stale", "01/04", ["Monday"], "9 AM - 10 AM", ["Low"]])
        self.assertEqual(self.db.entries(SCOPE, "c")[0]["name"], "Class")

    def test_time_alignment(self):
        morning = dict(event(["Monday", "Tuesday"], "9 AM", "10 AM", False),
                       created="2026-12-28", name="Study", priority="High")
        later = dict(morning, days=1, start="16:00", end="18:00")
        dates = week([morning, later], TODAY)
        bounds = week_bounds(dates)
        self.assertEqual(bounds, (540, 1080))
        self.assertEqual(time_y(540, bounds), HEADER)
        self.assertEqual(time_y(1080, bounds), BOTTOM)
        hour = time_y(600, bounds) - HEADER
        self.assertEqual(time_y(960, bounds) - time_y(600, bounds), 6 * hour)
        self.assertEqual(BOTTOM - time_y(960, bounds), 2 * hour)
        with Image.open(draw_grid(dates, TODAY, 0)) as image:
            for x in (GUTTER+20, GUTTER+COLUMN+20):
                self.assertEqual(image.getpixel((x, HEADER+20)), (64, 43, 59))
                self.assertEqual(image.getpixel((x, time_y(810, bounds))), (28, 34, 48))
            self.assertEqual(image.getpixel((GUTTER+20, BOTTOM-20)), (64, 43, 59))

    def test_overlap_and_page_alignment(self):
        first = dict(event(["All"], "8:05 AM", "9 AM", True),
                     created="2026-12-28", name="Class", priority="Low")
        overlap = dict(first, start="08:30", end="09:30")
        after = dict(first, start="09:30", end="10:00")
        self.assertEqual([(lane, n) for _,lane,n in lanes([first, overlap, after])],
                         [(0,2), (1,2), (0,1)])
        last = dict(first, start="17:10", end="17:15")
        dates = week([first, overlap, after, after, after, last], TODAY)
        self.assertEqual(week_bounds(dates), (485, 1035))
        notes = []
        with Image.open(draw_grid(dates, TODAY, 1, notes)) as image:
            self.assertEqual(image.getpixel((GUTTER+40, BOTTOM-2)), (97, 223, 173))
            self.assertEqual(image.getpixel((GUTTER+40, HEADER+20)), (28, 34, 48))
        self.assertEqual(len(notes), 7)
        self.assertEqual(notes[0][1]["start"], "17:10")

    def test_fixed_canvas(self):
        entry = dict(event(["All"], "1 PM", "2 PM", True), created="2026-12-28", name="W"*40, priority="Low")
        for count, page in [(0,0), (1,0), (6,0), (6,1)]:
            with Image.open(draw_grid(week([entry]*count, TODAY), TODAY, page)) as image:
                self.assertEqual(image.size, (2100, 1260))

    async def select_day(self, picker, day):
        button = next(b for b in picker.children if getattr(b, "day", None) == day)
        await button.callback(self.click)
        return picker.setup.prompt

    async def test_picker_autoselects_weekday(self):
        self.click.guild_id = None
        response = await self.command("/cadd Lab")
        self.assertTrue(response.kwargs["ephemeral"])
        picker = response.kwargs["view"]
        self.assertEqual(len([b for b in picker.children if hasattr(b, "day")]), 7)
        self.assertIn("Dec 28, 2026 – Jan 03, 2027", response.args[0])
        await picker.next_week.callback(self.click)
        picker = picker.setup.prompt
        self.assertEqual(picker.first, date(2027,1,4))
        choice = await self.select_day(picker, date(2027,1,7))
        self.assertIn("Thursday selected", choice.content)
        await choice.weekly.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        self.assertEqual([o.value for o in modal.days.options if o.default], ["Thursday"])
        self.assertTrue(modal.weekly)
        components = modal.to_dict()["components"]
        inputs = [["Thursday","Friday"], ["09:00"], [], ["10:00"], []]
        for label, value in zip(components, inputs, strict=True):
            label["component"]["values"] = value
        modal._refresh(self.click, components, {})
        await modal.on_submit(self.click)
        rows = self.db.entries((0,2), "c")
        self.assertEqual(rows[0]["created"], "2027-01-07")
        self.assertEqual(rows[0]["weekly"], 1)
        self.assertEqual(rows[0]["days"], 24)
        self.assertFalse(any(week(rows,TODAY).values()))
        self.assertTrue(week(rows,date(2027,1,14))[date(2027,1,14)])
        self.assertTrue(choice.is_finished())

    async def test_change_date_and_owner(self):
        picker = (await self.command("/cadd Read")).kwargs["view"]
        self.click.user = Obj(id=3)
        self.assertFalse(await picker.interaction_check(self.click))
        self.click.user = self.msg.author
        await picker.today.callback(self.click)
        choice = picker.setup.prompt
        self.assertEqual(choice.day, TODAY)
        await choice.back.callback(self.click)
        picker = choice.setup.prompt
        await picker.previous.callback(self.click)
        earlier = picker.setup.prompt
        self.assertEqual(earlier.first, date(2026,12,21))
        self.assertFalse(await choice.interaction_check(self.click))
        self.assertFalse(self.db.entries(SCOPE,"c"))

    async def test_date_shortcut_and_task_form(self):
        await self.client.tree.get_command("cadd").callback(self.click, "Study", "01/04")
        choice = self.click.response.send_message.call_args.kwargs["view"]
        self.assertIn("Monday selected", choice.content)
        await choice.once.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        self.assertEqual([o.value for o in modal.days.options if o.default], ["Monday"])
        self.assertFalse(modal.weekly)
        await self.command("/tadd Read")
        form = self.click.response.send_modal.call_args.args[0]
        self.assertEqual([c["label"] for c in form.to_dict()["components"]], ["Description", "Due date", "Importance"])

    async def test_distant_event(self):
        picker = (await self.command("/cadd Graduation")).kwargs["view"]
        for raw in ["02/30", "06/15"]:
            await picker.jump.callback(self.click)
            jump = self.click.response.send_modal.call_args.args[0]
            fields = jump.to_dict()["components"]
            fields[0]["component"]["value"] = raw
            jump._refresh(self.click, fields, {})
            await jump.on_submit(self.click)
            if raw == "02/30":
                self.assertIs(picker.setup.prompt, picker)
                self.assertIn("valid", self.click.response.send_message.call_args.args[0])
        choice = picker.setup.prompt
        self.assertIn("Tuesday selected", choice.content)
        await choice.once.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, [["Tuesday"], ["13:00"], ["Start:05"], ["15:00"], []], strict=True):
            label["component"]["values"] = value
        modal._refresh(self.click, components, {})
        await modal.on_submit(self.click)
        rows = Store(self.db.path).entries(SCOPE, "c")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["start"], rows[0]["end"]), ("13:05", "15:00"))
        target = date(2027, 6, 15)
        self.assertFalse(any(week(rows, TODAY).values()))
        self.assertTrue(week(rows, target)[target])
        self.assertFalse(any(week(rows, target+timedelta(weeks=1)).values()))
        self.assertIn("/cal date:2027-06-15", self.click.followup.send.call_args.args[0])
        self.assertIn("Graduation", str((await self.command("/cal 06/15")).kwargs["view"].to_components()))

    async def test_time_selects(self):
        await self.client.tree.get_command("cadd").callback(self.click, "Class")
        picker = self.click.response.send_message.call_args.kwargs["view"]
        choice = await self.select_day(picker, TODAY)
        await choice.once.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        components = modal.to_dict()["components"]
        self.assertEqual(len(components), 5)
        self.assertEqual([c["label"] for c in components[1::2]], ["Start time", "End time"])
        for control in (modal.start, modal.end):
            self.assertEqual([o.value for o in control.options], [f"{h:02}:00" for h in range(24)])

            self.assertEqual([control.options[i].label for i in (0, 9, 12, 13, 23)],
                             ["12 AM", "9 AM", "12 PM", "1 PM", "11 PM"])

    async def test_optional_minutes(self):
        inputs = [["Monday"], "", "1 PM - 1 PM", ["yes"], ["High"]]
        modal = await self.form("/cadd Studio", inputs, ["End:55", "Start:15"])
        for side, field in (("Start", modal.start_minutes), ("End", modal.end_minutes)):
            self.assertFalse(field.required)
            self.assertEqual((field.min_values, field.max_values), (0, 1))
            self.assertEqual({o.value for o in field.options}, {f"{side}:{m:02}" for m in range(5, 60, 5)})
        await modal.on_submit(self.click)
        row, = self.db.entries(SCOPE, "c")
        self.assertEqual((row["start"], row["end"], row["weekly"]), ("13:15", "13:55", 1))
        self.assertIn("1:15 PM–1:55 PM", self.click.followup.send.call_args.args[0])
        for values in (["Start:30", "End:15"], ["Start:15", "Start:20", "End:55"], ["End:15", "End:20"], ["End:07"]):
            modal = await self.form("/cadd Invalid", inputs, values)
            await modal.on_submit(self.click)
            self.assertIsNone(modal.setup.saved)

    async def test_independent_minutes(self):
        for options, expected in [([], ("09:00", "10:00")), (["Start:05"], ("09:05", "10:00")),
                                  (["End:35"], ("09:00", "10:35"))]:
            modal = await self.form("/cadd Lab", [["Monday"], "", "9 AM - 10 AM", ["no"], ["High"]], options)
            await modal.on_submit(self.click)
            row = next(r for r in self.db.entries(SCOPE, "c") if r["id"] == modal.setup.saved)
            self.assertEqual((row["start"], row["end"]), expected)
            self.assertEqual(row["priority"], "High")

    def test_clock_labels(self):
        self.assertEqual(clock_label("24:00"), "12 AM")
        self.assertEqual(clock_label("12:30"), "12:30 PM")
        self.assertEqual(clock_label("00:05"), "12:05 AM")
        self.assertEqual(clock_label("17:30"), "5:30 PM")

    async def test_popup_times(self):
        for times in ("11:00 - 12:00", "22:00 - 23:00", "00:00 - 01:00"):
            modal = await self.form("/cadd Class", [["Monday"], "", times, ["yes"], ["Low"]])
            await modal.on_submit(self.click)
            row = next(r for r in self.db.entries(SCOPE, "c") if r["id"] == modal.setup.saved)
            self.assertEqual(f"{row['start']} - {row['end']}", times)
            self.assertEqual((row["weekly"], row["priority"]), (1, "Low"))
        for times in ("09:00 - 08:00", "09:00 - 09:00", "23:00 - 00:00"):
            modal = await self.form("/cadd Wrong", [["Monday"], "", times, ["no"], ["Low"]])
            await modal.on_submit(self.click)
            self.assertIsNone(modal.setup.saved)
            self.assertIn("End time", self.click.response.send_message.call_args.args[0])
        self.assertEqual(len(self.db.entries(SCOPE, "c")), 3)

    async def test_task_order_by_due_then_importance(self):
        for name, priority, due in [
            ("Undated low", "Low", ""), ("Later", "High", "01/01"),
            ("First low", "Low", "12/31"), ("Medium", "Medium", "12/31"),
            ("High", "High", "12/31"), ("Earlier", "Low", "12/30"),
            ("Second low", "Low", "12/31"), ("Undated high", "High", ""),
        ]:
            self.db.add(SCOPE, "t", name, priority, TODAY, task("", due, TODAY))
        expected = ["Earlier", "High", "Medium", "First low", "Second low",
                    "Later", "Undated high", "Undated low"]
        parts = (await self.command("/todo")).kwargs["view"].to_components()
        labels = [row["components"][0]["label"].split(" · ")[0] for row in parts[1:-1]]
        self.assertEqual(labels, [f"#{i}  {name}" for i, name in enumerate(expected, 1)])
        await self.command("/tedit 4")
        modal = self.click.response.send_modal.call_args.args[0]
        self.assertEqual(modal.name_field.default, "First low")
        await self.submit_task_edit(modal, ["Promoted", "", "12/31", ["High"], ["open"]])
        self.assertIn("changed", (await self.command("/done 2")).args[0])
        await self.command("/todo")
        prompt = (await self.command("/tdel 2")).kwargs["view"]
        self.assertEqual(prompt.row["name"], "Promoted")
        await self.command("/done 2")
        self.assertNotIn("Promoted", [r["name"] for r in self.db.entries(SCOPE, "t")])

    async def test_numbering_and_checkboxes(self):
        self.db.add(SCOPE, "c", "Study", "Low", TODAY, event(["Friday"], "11:00", "12:00", True))
        self.db.add(SCOPE, "t", "Later", "Low", TODAY, task("", ""))
        self.db.add(SCOPE, "t", "First", "High", TODAY, task("", "12/31", TODAY))
        parts = (await self.command("/todo")).kwargs["view"].to_components()
        self.assertEqual(parts[1]["components"][0]["label"], "#1  First · Due 12/31")
        self.assertEqual(parts[2]["components"][0]["label"], "#2  Later")
        async def press(button):
            self.click.data = {"custom_id":button["custom_id"]}
            await self.client.on_interaction(self.click)
            return self.click.response.edit_message.call_args.kwargs["view"].to_components()
        checked = await press(parts[1]["components"][1])
        self.assertEqual(checked[1]["components"][1]["emoji"]["name"], "✅")
        self.assertEqual(len(self.db.entries(SCOPE, "t")), 2)
        await press(checked[1]["components"][1])
        self.assertFalse(self.db.entries(SCOPE,"t")[0]["checked"])
        await press(parts[1]["components"][1])
        refreshed = await press(checked[-1]["components"][0])
        self.assertEqual(refreshed[1]["components"][0]["label"], "#1  Later")
        prompt = (await self.command("/tdel 1")).kwargs["view"]
        await prompt.delete.callback(self.click)
        self.assertFalse(self.db.entries(SCOPE,"t"))
        self.assertTrue(self.db.entries(SCOPE,"c"))

    async def test_check_scope_and_persistence(self):
        for owner in (2,3):
            self.db.add((0,owner),"t","Example","High",TODAY,task("",""))
        self.click.data = {"custom_id":"check:2:1:0:task"}
        self.click.user = Obj(id=3)
        await self.client.on_interaction(self.click)
        self.assertFalse(self.db.entries(SCOPE,"t")[0]["checked"])
        self.click.user = self.msg.author
        await self.client.on_interaction(self.click)
        self.assertTrue(Store(self.db.path).entries(SCOPE,"t")[0]["checked"])
        await self.command("/todo")
        self.assertFalse(self.db.entries(SCOPE,"t"))
        self.assertTrue(self.db.entries((0,3),"t"))

    async def test_changed_numbers(self):
        self.db.add(SCOPE, "t", "Later", "Low", TODAY, task("", ""))
        await self.command("/todo")
        self.db.add(SCOPE, "t", "First", "High", TODAY, task("", "12/31", TODAY))
        self.assertIn("changed", (await self.command("/done 1")).args[0])
        self.assertEqual(len(self.db.entries(SCOPE, "t")), 2)

    async def test_clear_prompts(self):
        for scope in (SCOPE, (0,9), (0,3)):
            self.db.add(scope,"t","Example","High",TODAY,task("",""))
            self.db.add(scope,"c","Class","High",TODAY,event(["All"],"11:00","12:00",True))
        cancel = (await self.command("/cclear")).kwargs["view"]
        await cancel.cancel.callback(self.click)
        self.assertTrue(self.db.entries(SCOPE,"c"))
        for kind in ("c", "t"):
            prompt = (await self.command(f"/{kind}clear")).kwargs["view"]
            self.click.user = Obj(id=3)
            self.assertFalse(await prompt.interaction_check(self.click))
            self.click.user = self.msg.author
            self.assertTrue(await prompt.interaction_check(self.click))
            if kind == "t":
                self.db.add(SCOPE,"t","New","High",TODAY,task("",""))
            await prompt.confirm.callback(self.click)
            self.assertEqual([r["name"] for r in self.db.entries(SCOPE,kind)], ["New"] if kind=="t" else [])
            self.assertTrue(self.db.entries((0,9),kind))
            self.assertTrue(self.db.entries((0,3),kind))

    async def test_pages(self):
        for i in range(30):
            self.db.add(SCOPE, "c", "*" * 40, "High", TODAY, event(["All"], "12:00", "13:00", True))
            self.db.add(SCOPE, "t", "task", "Low", TODAY, task("", ""))
        grid, file = calendar_view(2, self.db.entries(SCOPE, "c"), TODAY)
        self.assertIn("Page 1/6", str(grid.to_components()))
        self.assertEqual(file.fp.read(4), b"\x89PNG")
        view = board("t", 2, self.db.entries(SCOPE, "t"), TODAY, 1)
        self.assertIn("2/4", str(view.to_components()))
        self.assertLessEqual(view.total_children_count, 40)
