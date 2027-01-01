import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LEVELS = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}


def monday(today):
    return today - timedelta(days=today.weekday())


def clock_label(value):
    hour, minute = map(int, value.split(":"))
    suffix = "AM" if hour % 24 < 12 else "PM"
    minutes = f":{minute:02}" if minute else ""
    return f"{hour % 12 or 12}{minutes} {suffix}"


def time_range(entry):
    return f"{clock_label(entry['start'])}–{clock_label(entry['end'])}"


def parse_time(raw):
    value = raw.strip().upper().replace(" ", "")
    for fmt in ("%H:%M", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(value, fmt).strftime("%H:%M")
        except ValueError:
            pass
    raise ValueError("Use a time like 09:30 or 2 PM.")


def event(days, start, end, repeat):
    start, end = parse_time(start), "24:00" if end == "24:00" else parse_time(end)
    if end <= start:
        raise ValueError("End time must follow start time on the same day.")
    if not days or not set(days) <= {*DAYS, "All"}:
        raise ValueError("Choose at least one day.")
    mask = 127 if "All" in days else sum(1 << DAYS.index(d) for d in set(days))
    return dict(days=mask, start=start, end=end, weekly=repeat)


def parse_date(raw, today):
    raw = raw.strip()
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    if re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}", raw):
        month, day = map(int, raw.split("/"))
        for year in range(today.year, today.year + 9):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate >= today:
                return candidate
    raise ValueError("Use a valid MM/DD or YYYY-MM-DD date.")


def schedule(days, raw_date, start, end, repeat, today):
    anchor = parse_date(raw_date, today) if raw_date.strip() else today
    if not date(2, 1, 1) <= anchor < date(9999, 1, 1):
        raise ValueError("Choose a date between years 0002 and 9998.")
    if raw_date.strip():
        weekday = DAYS[anchor.weekday()]
        if not days:
            days = [weekday]
        elif weekday not in days and "All" not in days:
            raise ValueError(f"{anchor:%m/%d/%Y} is a {weekday}. Include it or leave days blank.")
    return anchor, event(days, start, end, repeat)


def first_dates(anchor, mask):
    return [anchor + timedelta(days=i) for i in range(7)
            if mask & (1 << ((anchor.weekday() + i) % 7))]


def task(description, due, today=None):
    value = parse_date(due, today or date.today()).isoformat() if due.strip() else None
    return dict(description=description.strip(), due=value)


def occurs(row, day):
    age = (day - date.fromisoformat(row["created"])).days
    return (age >= 0 and (row["weekly"] or age < 7)
            and bool(row["days"] & (1 << day.weekday()))
            and day.isoformat() not in row.get("skipped", ()))


def next_occurrence(row, today, now):
    first = max(today, date.fromisoformat(row["created"]))
    if first == today and row["start"] < now:
        first += timedelta(days=1)
    # A repeating schedule has at least one candidate in each seven-day span.
    for offset in range(7 * (1 + len(row.get("skipped", ())))):
        day = first + timedelta(days=offset)
        if occurs(row, day):
            return day
    return None


def week(rows, today):
    first = monday(today)
    result = {}
    for i in range(7):
        day = first + timedelta(days=i)
        result[day] = [row for row in rows if occurs(row, day)]
    return result


class Store:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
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
                CREATE TABLE IF NOT EXISTS notifications(
                    owner INTEGER PRIMARY KEY, guild INTEGER NOT NULL,
                    channel INTEGER NOT NULL, importance TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reminders_sent(
                    entry INTEGER, day TEXT, PRIMARY KEY(entry,day)
                );
            """)

            if "public" not in {r["name"] for r in db.execute("PRAGMA table_info(notifications)")}:
                db.execute("ALTER TABLE notifications ADD COLUMN public INTEGER NOT NULL DEFAULT 0")

            if "checked" not in {r["name"] for r in db.execute("PRAGMA table_info(entries)")}:
                db.execute("ALTER TABLE entries ADD COLUMN checked INTEGER NOT NULL DEFAULT 0")

            columns = {r["name"] for r in db.execute("PRAGMA table_info(entries)")}
            if "skipped" not in columns:
                db.execute("ALTER TABLE entries ADD COLUMN skipped TEXT NOT NULL DEFAULT '[]'")
            if "revision" not in columns:
                db.execute("ALTER TABLE entries ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")

            # Retire public refresh targets before combining each owner's agendas.
            db.execute("DELETE FROM calendars WHERE guild <> 0")
            db.execute("UPDATE entries SET guild=0 WHERE guild <> 0")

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

    def entries(self, scope, kind, refresh=False):
        with closing(self.connect()) as db, db:
            if refresh and kind == "t":
                db.execute("DELETE FROM entries WHERE guild=? AND owner=? AND kind='t' AND checked=1", scope)
            order = "start, id" if kind == "c" else """
                due IS NULL, due,
                CASE priority WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END,
                id"""
            rows = db.execute("SELECT * FROM entries WHERE guild=? AND owner=? AND kind=? ORDER BY " + order,
                              (*scope, kind)).fetchall()

            if kind == "c":
                return [dict(row, skipped=json.loads(row["skipped"])) for row in rows]
            return rows

    def change_event(self, scope, row, occurrence=None, replacement=None):
        """Atomically edit or delete a schedule, or detach just one date."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("""SELECT * FROM entries WHERE guild=? AND owner=? AND kind='c'
                                AND id=? AND revision=?""", (*scope, row["id"], row["revision"])).fetchone()
            if old is None:
                raise ValueError("That schedule changed. Run the command again.")
            if occurrence is not None:
                skipped = json.loads(old["skipped"])
                if not occurs(dict(old, skipped=skipped), occurrence):
                    raise ValueError("That occurrence is no longer scheduled.")
                skipped.append(occurrence.isoformat())
                remaining = old["weekly"] or any(
                    day.isoformat() not in skipped
                    for day in first_dates(date.fromisoformat(old["created"]), old["days"])
                )
                if remaining:
                    db.execute("UPDATE entries SET skipped=?, revision=revision+1 WHERE id=?",
                               (json.dumps(skipped), old["id"]))
                else:
                    db.execute("DELETE FROM entries WHERE id=?", (old["id"],))
                if replacement:
                    name, priority, anchor, fields = replacement
                    db.execute("""INSERT INTO entries(guild,owner,kind,name,priority,created,days,start,end,weekly)
                                  VALUES(?,?,'c',?,?,?,?,?,?,0)""",
                               (*scope, name, priority, anchor.isoformat(), 1 << anchor.weekday(),
                                fields["start"], fields["end"]))
            elif replacement:
                name, priority, anchor, fields = replacement
                db.execute("""UPDATE entries SET name=?,priority=?,created=?,days=?,start=?,end=?,weekly=?,
                              revision=revision+1 WHERE id=?""",
                           (name, priority, anchor.isoformat(), fields["days"], fields["start"],
                            fields["end"], fields["weekly"], old["id"]))
            else:
                db.execute("DELETE FROM entries WHERE id=?", (old["id"],))

    def change_task(self, scope, row, replacement=None):
        # Match both owner and revision so a stale dialog cannot overwrite a newer edit.
        where = "WHERE guild=? AND owner=? AND kind='t' AND id=? AND revision=?"
        key = (*scope, row["id"], row["revision"])
        with closing(self.connect()) as db, db:
            if replacement is None:
                result = db.execute("DELETE FROM entries " + where, key)
            else:
                name, priority, fields, checked = replacement
                result = db.execute("""UPDATE entries SET name=?,priority=?,description=?,due=?,checked=?,
                                       revision=revision+1 """ + where,
                                    (name, priority, fields["description"], fields["due"], checked, *key))
            return result.rowcount

    def check_task(self, scope, number, checked):
        with closing(self.connect()) as db, db:
            return db.execute("""UPDATE entries SET checked=?, revision=revision+1
                                 WHERE guild=? AND owner=? AND kind='t' AND id=?""",
                              (checked, *scope, number)).rowcount

    def clear(self, scope, kind, through):
        with closing(self.connect()) as db, db:
            return db.execute("DELETE FROM entries WHERE guild=? AND owner=? AND kind=? AND id<=?",
                              (*scope, kind, through)).rowcount

    def remove(self, scope, kind, number):
        with closing(self.connect()) as db, db:
            return db.execute("DELETE FROM entries WHERE guild=? AND owner=? AND kind=? AND id=?",
                              (*scope, kind, number)).rowcount

    def recycle_events(self, today, retention_days):
        if retention_days < 0 or retention_days >= today.toordinal() - 1:
            return 0
        cutoff = today - timedelta(days=retention_days)
        # A one-time schedule can cover several dates in its first seven days.
        earliest = date.fromordinal(max(1, cutoff.toordinal() - 6))
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM entries WHERE kind='c' AND weekly=0 AND created < ?",
                       (earliest.isoformat(),))
            candidates = db.execute("""SELECT id, created, days, skipped FROM entries
                                       WHERE kind='c' AND weekly=0 AND created < ?""",
                                    (cutoff.isoformat(),)).fetchall()
            for row in candidates:
                skipped = json.loads(row["skipped"])
                dates = first_dates(date.fromisoformat(row["created"]), row["days"])
                if not any(day >= cutoff and day.isoformat() not in skipped for day in dates):
                    db.execute("DELETE FROM entries WHERE id=?", (row["id"],))
            return db.total_changes

    def notification_settings(self, owner):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM notifications WHERE owner=?", (owner,)).fetchone()

    def set_notifications(self, owner, guild, channel, setting, previous=None):
        with closing(self.connect()) as db, db:
            if setting == "off":
                db.execute("DELETE FROM notifications WHERE owner=?", (owner,))
            elif setting == "private":
                db.execute("UPDATE notifications SET public=0 WHERE owner=?", (owner,))
            else:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT * FROM notifications WHERE owner=?", (owner,)).fetchone()
                if setting == "public":
                    if current != previous:
                        raise ValueError("Settings changed. Run /notify again to confirm.")
                    importance = current["importance"] if current else "all"
                    public = True
                else:
                    importance = setting
                    public = bool(current and current["public"])
                db.execute("""INSERT OR REPLACE INTO notifications(owner,guild,channel,importance,public)
                              VALUES(?,?,?,?,?)""", (owner, guild, channel, importance, public))
                return public

    def pending_reminders(self, now):
        today = now.date()
        tomorrow = today + timedelta(days=1)
        limit = now + timedelta(hours=1)
        groups = {}
        with closing(self.connect()) as db, db:
            # Only today's and tomorrow's occurrences can still be eligible.
            db.execute("DELETE FROM reminders_sent WHERE day < ?", (today.isoformat(),))
            for day in (today, tomorrow):
                low = now.strftime("%H:%M") if day == today else ""
                high = limit.strftime("%H:%M") if day == limit.date() else "24:00"
                tasks_due = day == tomorrow and now.hour >= 9
                events_due = day <= limit.date()
                if not (events_due or tasks_due):
                    continue
                rows = db.execute("""
                    SELECT e.*, n.guild AS server, n.channel, :day AS occurrence FROM notifications n
                    JOIN entries e ON e.guild=0 AND e.owner=n.owner
                    LEFT JOIN reminders_sent s ON s.entry=e.id AND s.day=:day
                    WHERE s.entry IS NULL AND (n.importance='all' OR n.importance=lower(e.priority))
                      AND ((:events AND e.kind='c' AND e.start>:low AND e.start<=:high
                            AND e.created<=:day AND (e.weekly OR e.created>=:earliest))
                        OR (:tasks AND e.kind='t' AND e.checked=0 AND e.due=:day))
                """, dict(day=day.isoformat(), events=events_due, low=low, high=high,
                          earliest=(day - timedelta(days=6)).isoformat(), tasks=tasks_due))
                for row in rows:
                    if row["kind"] == "c" and not occurs(dict(row, skipped=json.loads(row["skipped"])), day):
                        continue
                    key = (row["server"], row["channel"], row["owner"])
                    groups.setdefault(key, []).append(row)
        return groups

    def mark_reminded(self, items):
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO reminders_sent VALUES(?,?)",
                           [(item["id"], item["occurrence"]) for item in items])

    def track(self, scope, channel, message, today):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO calendars VALUES(?,?,?,?,?)",
                       (*scope, channel, message, today.isoformat()))

    def stale(self, today):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM calendars WHERE guild=0 AND refreshed != ?", (today.isoformat(),)).fetchall()

    def update(self, message, today=None):
        with closing(self.connect()) as db, db:
            if today:
                db.execute("UPDATE calendars SET refreshed=? WHERE message=?", (today.isoformat(), message))
            else:
                db.execute("DELETE FROM calendars WHERE message=?", (message,))
