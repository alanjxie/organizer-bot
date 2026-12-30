import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

DAYS = ("Mon", "Tues", "Wed", "Thurs", "Fri", "Sat", "Sun")
LEVELS = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}


def monday(today):
    return today - timedelta(days=today.weekday())


def parse_time(raw):
    value = raw.strip().upper().replace(" ", "")
    for fmt in ("%H:%M", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(value, fmt).strftime("%H:%M")
        except ValueError:
            pass
    raise ValueError("Use a time like 09:30 or 2 PM.")


def event(days, start, end, repeat):
    start, end = parse_time(start), parse_time(end)
    if end <= start:
        raise ValueError("End time must follow start time on the same day.")
    if not days or not set(days) <= {*DAYS, "All"}:
        raise ValueError("Choose at least one day.")
    mask = 127 if "All" in days else sum(1 << DAYS.index(d) for d in set(days))
    return dict(days=mask, start=start, end=end, weekly=repeat)


def task(description, due):
    due = due.strip()
    if due:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
                raise ValueError
            date.fromisoformat(due)
        except ValueError:
            raise ValueError("Enter a real due date in YYYY-MM-DD format or leave it blank.")
    return dict(description=description.strip(), due=due or None)


def week(rows, today):
    first = monday(today)
    result = {}
    for i in range(7):
        day = first + timedelta(days=i)
        result[day] = []
        for row in rows:
            age = (day - date.fromisoformat(row["created"])).days
            if row["days"] & (1 << i) and age >= 0 and (row["weekly"] or age < 7):
                result[day].append(row)
    return result


class Store:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS entries(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER, owner INTEGER,
                    kind TEXT, name TEXT, priority TEXT, created TEXT,
                    days INTEGER, start TEXT, end TEXT, weekly INTEGER,
                    description TEXT, due TEXT
                );
                CREATE INDEX IF NOT EXISTS agenda ON entries(guild,owner,kind);
                CREATE TABLE IF NOT EXISTS calendars(
                    guild INTEGER, owner INTEGER, channel INTEGER, message INTEGER,
                    refreshed TEXT, PRIMARY KEY(guild,owner)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def add(self, scope, kind, name, priority, today, fields):
        params = dict.fromkeys(("days", "start", "end", "weekly", "description", "due"))
        params.update(fields)
        params.update(guild=scope[0], owner=scope[1], kind=kind, name=name,
                      priority=priority, created=today.isoformat())
        with closing(self.connect()) as db, db:
            return db.execute("""
                INSERT INTO entries(guild,owner,kind,name,priority,created,days,start,end,weekly,description,due)
                VALUES(:guild,:owner,:kind,:name,:priority,:created,:days,:start,:end,:weekly,:description,:due)
            """, params).lastrowid

    def entries(self, scope, kind):
        with closing(self.connect()) as db:
            return db.execute("""SELECT * FROM entries WHERE guild=? AND owner=? AND kind=?
                                 ORDER BY due IS NULL,due,start,id""", (*scope, kind)).fetchall()

    def remove(self, scope, kind, number):
        with closing(self.connect()) as db, db:
            return db.execute("DELETE FROM entries WHERE guild=? AND owner=? AND kind=? AND id=?",
                              (*scope, kind, number)).rowcount

    def track(self, scope, channel, message, today):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO calendars VALUES(?,?,?,?,?)",
                       (*scope, channel, message, today.isoformat()))

    def stale(self, today):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM calendars WHERE refreshed != ?", (today.isoformat(),)).fetchall()

    def update(self, message, today=None):
        with closing(self.connect()) as db, db:
            if today:
                db.execute("UPDATE calendars SET refreshed=? WHERE message=?", (today.isoformat(), message))
            else:
                db.execute("DELETE FROM calendars WHERE message=?", (message,))
