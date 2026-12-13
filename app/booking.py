"""Appointment book. Adapted from Saad-Umar/urdu-voice-agent (MIT).
SQLite storage so bookings survive restarts."""
from __future__ import annotations
import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE, SLOT_MINUTES = time(10, 0), time(19, 0), 30
CLOSED_DAYS = {6}  # Sunday
SERVICES = ["General consultation", "Dental check-up", "Skin consultation", "Follow-up visit"]


class AppointmentBook:
    def __init__(self, path: str = "bookings.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS appts(name TEXT, phone TEXT, service TEXT, start TEXT UNIQUE, lang TEXT)")

    def slots_for(self, day: date, now: datetime | None = None) -> list[time]:
        if day.weekday() in CLOSED_DAYS:
            return []
        now = now or datetime.now(TZ)
        taken = {r[0] for r in self.db.execute("SELECT start FROM appts WHERE start LIKE ?", (day.isoformat() + "%",))}
        out, t = [], datetime.combine(day, OPEN, TZ)
        while t < datetime.combine(day, CLOSE, TZ):
            if t.isoformat() not in taken and t > now:
                out.append(t.time())
            t += timedelta(minutes=SLOT_MINUTES)
        return out

    def book(self, name, phone, service, day: date, at: time, lang="en-IN", now=None) -> dict:
        if service not in SERVICES:
            raise ValueError("Unknown service.")
        if at not in self.slots_for(day, now):
            raise ValueError("That slot is not available.")
        start = datetime.combine(day, at, TZ)
        self.db.execute("INSERT INTO appts VALUES(?,?,?,?,?)", (name, phone, service, start.isoformat(), lang))
        self.db.commit()
        return {"name": name, "service": service, "when": start.strftime("%A %d %B, %I:%M %p")}

    def all(self):
        return self.db.execute("SELECT name, phone, service, start, lang FROM appts ORDER BY start").fetchall()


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
