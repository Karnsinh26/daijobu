from datetime import date, datetime, time
import pytest
from app.booking import TZ, AppointmentBook

NOW = datetime(2026, 12, 14, 8, 0, tzinfo=TZ)  # a Monday morning

def test_slots_and_double_booking(tmp_path):
    b = AppointmentBook(str(tmp_path / "t.db"))
    day = date(2026, 12, 14)
    assert len(b.slots_for(day, NOW)) == 18
    b.book("Karnsinh", "+91", "Dental check-up", day, time(10, 0), now=NOW)
    assert time(10, 0) not in b.slots_for(day, NOW)
    with pytest.raises(ValueError):
        b.book("X", "+91", "Dental check-up", day, time(10, 0), now=NOW)

def test_sunday_closed(tmp_path):
    assert AppointmentBook(str(tmp_path / "t.db")).slots_for(date(2026, 12, 13), NOW) == []
