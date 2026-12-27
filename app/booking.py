"""Appointment book + the owner's availability.
Booking logic adapted from Saad-Umar/urdu-voice-agent (MIT); owner availability,
cancellations and delay notices are Daijobu additions. SQLite so data survives restarts."""
from __future__ import annotations
import sqlite3
from datetime import date, datetime, time, timedelta

from .business import TZ, COUNTRY, SUBDIV
import holidays as _holidays
OPEN, CLOSE, SLOT_MINUTES = time(10, 0), time(19, 0), 30
CLOSED_DAYS = {6}  # Sunday
SERVICES = ["Dental check-up", "Teeth cleaning", "Tooth pain / emergency", "Filling", "Follow-up visit"]  # per business; demo = dental clinic


class AppointmentBook:
    def __init__(self, path: str = "bookings.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS appts(name TEXT, phone TEXT, service TEXT, start TEXT UNIQUE, lang TEXT)")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(appts)")}
        if "status" not in cols:  # migrate older databases
            self.db.execute("ALTER TABLE appts ADD COLUMN status TEXT DEFAULT 'booked'")
        # periods when the owner/doctor is unavailable: leave, holiday, emergency
        if "urgent" not in cols:
            self.db.execute("ALTER TABLE appts ADD COLUMN urgent INTEGER DEFAULT 0")
        self.db.execute("CREATE TABLE IF NOT EXISTS blocks(start TEXT, end TEXT, reason TEXT)")
        # callers Daijobu couldn't fully help, or who asked to be called back
        self.db.execute("CREATE TABLE IF NOT EXISTS callbacks(phone TEXT, name TEXT, reason TEXT, urgent INTEGER, lang TEXT, at TEXT, done INTEGER DEFAULT 0)")
        self.on_event = None      # called with ("booked" | "cancelled" | "callback", details) after a caller changes something
        self.holidays = _holidays.country_holidays(COUNTRY, subdiv=SUBDIV)
        self.db.commit()

    def _event(self, kind: str, **details):
        if self.on_event:
            try:
                self.on_event(kind, details)
            except Exception as e:      # telling the owner must never undo or break a booking
                print(f"EVENT FAILED: {type(e).__name__}: {e}")

    # ---------- availability ----------
    def _blocked(self, t: datetime) -> str | None:
        """Return the owner's reason if `t` falls inside an unavailable period."""
        for s, e, reason in self.db.execute("SELECT start, end, reason FROM blocks"):
            if datetime.fromisoformat(s) <= t < datetime.fromisoformat(e):
                return reason
        return None

    def holiday(self, day: date) -> str | None:
        """Name of the national/public holiday in the business's country, if any."""
        return self.holidays.get(day)

    @staticmethod
    def all_slots(day: date) -> list[time]:
        """Every slot of an open day, free or not."""
        n = (CLOSE.hour * 60 + CLOSE.minute - OPEN.hour * 60 - OPEN.minute) // SLOT_MINUTES
        return [(datetime.combine(day, OPEN) + timedelta(minutes=SLOT_MINUTES * i)).time() for i in range(n)]

    def slots_for(self, day: date, now: datetime | None = None) -> list[time]:
        if day.weekday() in CLOSED_DAYS or self.holiday(day):
            return []
        now = now or datetime.now(TZ)
        taken = {r[0] for r in self.db.execute(
            "SELECT start FROM appts WHERE start LIKE ? AND status='booked'", (day.isoformat() + "%",))}
        out, t = [], datetime.combine(day, OPEN, TZ)
        while t < datetime.combine(day, CLOSE, TZ):
            if t.isoformat() not in taken and t > now and not self._blocked(t):
                out.append(t.time())
            t += timedelta(minutes=SLOT_MINUTES)
        return out

    def why_unavailable(self, day: date, at: time) -> str | None:
        """A caller-friendly reason a slot can't be booked (used by the agent)."""
        t = datetime.combine(day, at, TZ)
        if day.weekday() in CLOSED_DAYS:
            return "The clinic is closed on Sundays."
        if self.holiday(day):
            return f"The clinic is closed that day for {self.holiday(day)}."
        reason = self._blocked(t)
        if reason:
            return f"The doctor is unavailable then ({reason})."
        return None

    # ---------- bookings ----------
    def book(self, name, phone, service, day: date, at: time, lang="en-IN", now=None, urgent=False) -> dict:
        if service not in SERVICES:
            raise ValueError("Unknown service.")
        if at not in self.slots_for(day, now):
            raise ValueError(self.why_unavailable(day, at) or "That slot is not available.")
        start = datetime.combine(day, at, TZ)
        self.db.execute("DELETE FROM appts WHERE start=? AND status!='booked'", (start.isoformat(),))
        self.db.execute("INSERT INTO appts(name, phone, service, start, lang, status, urgent) VALUES(?,?,?,?,?, 'booked', ?)",
                        (name, phone, service, start.isoformat(), lang, int(urgent)))
        self.db.commit()
        self._event("booked", name=name, phone=phone, service=service, start=start.isoformat(), lang=lang, urgent=urgent)
        return {"name": name, "service": service, "when": start.strftime("%A %d %B, %-I:%M %p")}

    def cancel(self, phone: str, name: str, day: date, at: time) -> bool:
        """Customer cancels their own booking. Matches on phone or name + exact time."""
        start = datetime.combine(day, at, TZ).isoformat()
        rows = self.db.execute("SELECT name, phone, service, start, lang FROM appts WHERE status='booked' AND start=? AND (phone=? OR lower(name)=lower(?))",
                               (start, phone, name)).fetchall()
        cur = self.db.execute("UPDATE appts SET status='cancelled_by_customer' WHERE status='booked' AND start=? AND (phone=? OR lower(name)=lower(?))",
                              (start, phone, name))
        self.db.commit()
        for r in rows:
            self._event("cancelled", **dict(zip(["name", "phone", "service", "start", "lang"], r)))
        return cur.rowcount > 0

    def find_bookings(self, phone: str, name: str = "") -> list[dict]:
        rows = self.db.execute("SELECT name, service, start FROM appts WHERE status='booked' AND (phone=? OR lower(name)=lower(?)) ORDER BY start",
                               (phone, name)).fetchall()
        return [{"name": n, "service": s, "when": datetime.fromisoformat(t).strftime("%A %d %B, %-I:%M %p"),
                 "day": t[:10], "time": t[11:16]} for n, s, t in rows]

    def add_callback(self, phone, name, reason, urgent=False, lang="en-IN"):
        self.db.execute("INSERT INTO callbacks(phone, name, reason, urgent, lang, at) VALUES(?,?,?,?,?,?)",
                        (phone, name, reason, int(urgent), lang, datetime.now(TZ).isoformat()))
        self.db.commit()
        self._event("callback", name=name, phone=phone, reason=reason, urgent=urgent, lang=lang)

    def open_callbacks(self):
        return self.db.execute("SELECT phone, name, reason, urgent, lang, at FROM callbacks WHERE done=0 ORDER BY urgent DESC, at").fetchall()

    def all(self):
        return self.db.execute("SELECT name, phone, service, start, lang, status FROM appts ORDER BY start").fetchall()

    # ---------- owner side ----------
    def mark_unavailable(self, start: datetime, end: datetime, reason: str) -> list[dict]:
        """Owner takes leave / has an emergency. Blocks the period, cancels clashing
        bookings and returns them so Daijobu can apologise and offer new slots."""
        self.db.execute("INSERT INTO blocks VALUES(?,?,?)", (start.isoformat(), end.isoformat(), reason))
        rows = self.db.execute("SELECT name, phone, service, start, lang FROM appts WHERE status='booked' AND start>=? AND start<?",
                               (start.isoformat(), end.isoformat())).fetchall()
        self.db.execute("UPDATE appts SET status='cancelled_by_owner' WHERE status='booked' AND start>=? AND start<?",
                        (start.isoformat(), end.isoformat()))
        self.db.commit()
        return [dict(zip(["name", "phone", "service", "start", "lang"], r)) for r in rows]

    def upcoming_between(self, start: datetime, end: datetime) -> list[dict]:
        rows = self.db.execute("SELECT name, phone, service, start, lang FROM appts WHERE status='booked' AND start>=? AND start<?",
                               (start.isoformat(), end.isoformat())).fetchall()
        return [dict(zip(["name", "phone", "service", "start", "lang"], r)) for r in rows]

    def move(self, old_start: str, new: datetime) -> bool:
        """Owner moves a booking to a free time. False if the time isn't free or the booking is gone."""
        if new.time() not in self.slots_for(new.date()):
            return False
        self.db.execute("DELETE FROM appts WHERE start=? AND status!='booked'", (new.isoformat(),))
        cur = self.db.execute("UPDATE appts SET start=? WHERE start=? AND status='booked'", (new.isoformat(), old_start))
        self.db.commit()
        return cur.rowcount == 1

    def change(self, old_start: str, new: datetime) -> bool:
        """The customer moves their own booking."""
        row = self.db.execute("SELECT name, phone, service, lang FROM appts WHERE start=? AND status='booked'", (old_start,)).fetchone()
        if not row or not self.move(old_start, new):
            return False
        self._event("changed", **dict(zip(["name", "phone", "service", "lang"], row)), old=old_start, start=new.isoformat())
        return True

    def rename(self, start: str, name: str) -> bool:
        """The customer corrects the name on their own booking."""
        row = self.db.execute("SELECT name, phone, service, lang FROM appts WHERE start=? AND status='booked'", (start,)).fetchone()
        if not row or not name.strip():
            return False
        self.db.execute("UPDATE appts SET name=? WHERE start=? AND status='booked'", (name.strip(), start))
        self.db.commit()
        self._event("renamed", name=name.strip(), phone=row[1], service=row[2], lang=row[3], old=row[0], start=start)
        return True

    def allow_call(self, who: str, per_day: int, per_number: int, now: datetime | None = None) -> bool:
        """Protects the phone credit. Counts today's calls; the caller's number is stored only as a fingerprint."""
        import hashlib
        day = (now or datetime.now(TZ)).date().isoformat()
        tag = hashlib.sha256(f"{day}{who}".encode()).hexdigest()[:16]
        self.db.execute("CREATE TABLE IF NOT EXISTS calls(day TEXT, who TEXT)")
        self.db.execute("DELETE FROM calls WHERE day<?", (day,))
        total = self.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
        mine = self.db.execute("SELECT COUNT(*) FROM calls WHERE who=?", (tag,)).fetchone()[0]
        ok = total < per_day and mine < per_number
        if ok:
            self.db.execute("INSERT INTO calls VALUES(?,?)", (day, tag))
        self.db.commit()
        return ok

    def _day_range(self, day: date):
        a = datetime.combine(day, time(0, 0), TZ)
        return a.isoformat(), (a + timedelta(days=1)).isoformat()

    def blocks_on(self, day: date) -> list:
        a, b = self._day_range(day)
        return self.db.execute("SELECT start, end, reason FROM blocks WHERE start>=? AND start<?", (a, b)).fetchall()

    def blocks_after(self, now: datetime) -> list:
        return self.db.execute("SELECT start, end, reason FROM blocks WHERE end>? ORDER BY start", (now.isoformat(),)).fetchall()

    def unblock(self, day: date):
        self.db.execute("DELETE FROM blocks WHERE start>=? AND start<?", self._day_range(day))
        self.db.commit()

    def next_free_slots(self, after: datetime, count: int = 3) -> list[datetime]:
        out, day = [], after.date()
        for _ in range(14):
            for t in self.slots_for(day, now=after):
                out.append(datetime.combine(day, t, TZ))
                if len(out) == count:
                    return out
            day += timedelta(days=1)
        return out


def parse_day(v: str) -> date:
    today = datetime.now(TZ).date()
    v = v.strip().lower()
    if v == "today":
        return today
    if v == "tomorrow":
        return today + timedelta(days=1)
    return date.fromisoformat(v)


def parse_time(v: str) -> time:
    return time.fromisoformat(v.strip())
