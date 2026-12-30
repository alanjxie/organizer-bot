import asyncio
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import discord as d

from agenda import Store, event, task, week
from bot import Organizer, board, calendar_pages

TODAY = date(2026, 12, 30)
SCOPE = (1, 2)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "test.db")
        self.client = Organizer(self.db, "PT")
        self.client.today = lambda: TODAY
        self.msg = Obj(author=Obj(id=2, bot=False), guild=Obj(id=1),
                       channel=Obj(id=3, send=AsyncMock(return_value=Obj(id=4, edit=AsyncMock()))))
        self.click = Obj(guild_id=1, user=self.msg.author, response=AsyncMock(),
                         message=self.msg.channel.send.return_value, client=self.client,
                         followup=AsyncMock(), type=d.InteractionType.component)

    async def command(self, content):
        self.msg.content = content
        await self.client.on_message(self.msg)
        return self.msg.channel.send.call_args

    async def form(self, command, inputs):
        setup = (await self.command(command)).kwargs["view"]
        await setup.open_form.callback(self.click)
        modal = self.click.response.send_modal.call_args.args[0]
        components = modal.to_dict()["components"]
        for label, value in zip(components, inputs, strict=True):
            item = label["component"]
            item["values" if item["type"] == 3 else "value"] = value
        modal._refresh(self.click, components, {})
        return modal

    async def test_event_and_duplicate(self):
        modal = await self.form("!cadd Study group", [["All"], "9 AM", "10:30", ["yes"], ["High"]])
        await asyncio.gather(modal.on_submit(self.click), modal.on_submit(self.click))
        rows = Store(self.db.path).entries(SCOPE, "c")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Study group")
        self.assertEqual(rows[0]["priority"], "High")
        self.assertEqual(sum(map(len, week(rows, TODAY).values())), 5)
        self.assertEqual(sum(map(len, week(rows, TODAY + timedelta(days=7)).values())), 7)
        self.assertIn("09:00", str((await self.command("!cal")).kwargs["view"].to_components()))
        await self.command("!cdel #1")
        self.assertFalse(self.db.entries(SCOPE, "c"))

    async def test_all_option(self):
        modal = await self.form("!cadd Read --all", [["All"], "9 AM", "10 AM", ["no"], ["Low"]])
        self.assertEqual(modal.setup.name, "Read")
        self.assertTrue(modal.days.options[-1].default)

    async def test_task(self):
        modal = await self.form("!tadd Task name", ["private", "2027-01-01", ["Low"]])
        await modal.on_submit(self.click)
        result = str((await self.command("!todo")).kwargs["view"].to_components())
        self.assertIn("Task name", result)
        self.assertIn("2027-01-01", result)
        self.assertNotIn("private", result)
        self.click.data = {"custom_id": "detail:2:1"}
        await self.client.on_interaction(self.click)
        reply = self.click.response.send_message.call_args
        self.assertIn("private", reply.args[0])
        self.assertTrue(reply.kwargs["ephemeral"])
        self.click.user = Obj(id=10)
        await self.client.on_interaction(self.click)
        self.assertNotIn("private", self.click.response.send_message.call_args.args[0])
        await self.command("!done 1")
        self.assertFalse(self.db.entries(SCOPE, "t"))

    async def test_scope(self):
        modal = await self.form("!tadd Task", ["", "", ["Medium"]])
        self.click.user = Obj(id=5)
        await modal.on_submit(self.click)
        self.assertFalse(self.db.entries(SCOPE, "t"))
        number = self.db.add(SCOPE, "t", "Task", "Low", TODAY, task("", ""))
        for scope in [(5, 2), (1, 5)]:
            self.assertFalse(self.db.remove(scope, "t", number))
        self.assertFalse(self.db.remove(SCOPE, "c", number))
        await self.command("!tdel 1")
        self.assertFalse(self.db.entries(SCOPE, "t"))

    def test_once_and_sort(self):
        for start in ["14:00", "09:00"]:
            self.db.add(SCOPE, "c", start, "Medium", TODAY, event(["Mon", "Fri"], start, "17:00", False))
        rows = self.db.entries(SCOPE, "c")
        current = week(rows, TODAY)
        self.assertFalse(current[date(2026, 12, 28)])
        self.assertEqual(current[date(2027, 1, 1)][0]["start"], "09:00")
        following = week(rows, date(2027, 1, 4))
        self.assertEqual(sum(map(len, following.values())), 2)
        self.assertFalse(any(week(rows, date(2027, 1, 11)).values()))

    async def test_auto_update(self):
        await self.command("!cal")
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
        self.assertIn("name", (await self.command("!tadd")).args[0])
        self.assertIn("ID", (await self.command("!tdel abc")).args[0])
        self.msg.channel.send.side_effect = d.Forbidden(Obj(status=403, reason="Denied"), "Denied")
        with self.assertLogs("organizer", level="WARNING"):
            await self.command("!cal")

    def test_validation(self):
        for start in ("18:00", "25:00", "noon"):
            with self.assertRaises(ValueError):
                event(["Fri"], start, "17:00", False)
        with self.assertRaises(ValueError):
            task("", "2027-02-29")

    async def test_pages(self):
        for i in range(30):
            self.db.add(SCOPE, "c", "*" * 40, "High", TODAY, event(["All"], "12:00", "13:00", True))
            self.db.add(SCOPE, "t", "task", "Low", TODAY, task("", ""))
        pages = calendar_pages(self.db.entries(SCOPE, "c"), TODAY, "PT")
        self.assertTrue(len(pages) > 1 and all(len(p) < 2000 for p in pages))
        view = board("t", 2, self.db.entries(SCOPE, "t"), TODAY, "PT", 1)
        self.assertIn("2/4", str(view.to_components()))
        self.assertLessEqual(view.total_children_count, 40)
