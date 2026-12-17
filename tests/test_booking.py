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


def test_owner_leave_blocks_and_cancels(tmp_path):
    b = AppointmentBook(str(tmp_path / "t.db"))
    day = date(2026, 12, 14)
    b.book("Aarav", "+91", "Dental check-up", day, time(17, 0), "mr-IN", now=NOW)
    affected = b.mark_unavailable(datetime(2026, 12, 14, 16, 0, tzinfo=TZ), datetime(2026, 12, 14, 19, 0, tzinfo=TZ), "emergency surgery")
    assert [a["name"] for a in affected] == ["Aarav"]
    assert time(17, 0) not in b.slots_for(day, NOW)          # can't rebook in the blocked period
    assert "emergency surgery" in b.why_unavailable(day, time(17, 30))
    assert b.next_free_slots(datetime(2026, 12, 14, 16, 0, tzinfo=TZ))[0].day == 15  # offers next day


def test_national_holiday_closed(tmp_path):
    b = AppointmentBook(str(tmp_path / "t.db"))
    xmas = date(2026, 12, 25)  # public holiday in the default country (IN)
    assert b.holiday(xmas)
    assert b.slots_for(xmas, NOW) == []
    assert "closed" in b.why_unavailable(xmas, time(11, 0))


def test_customer_cancel_and_callback(tmp_path):
    b = AppointmentBook(str(tmp_path / "t.db"))
    day = date(2026, 12, 15)
    b.book("Mei Lin", "+86100", "Dental check-up", day, time(14, 0), "cmn-CN", now=NOW)
    assert b.find_bookings("+86100")[0]["time"] == "14:00"
    assert b.cancel("+86100", "", day, time(14, 0))
    assert time(14, 0) in b.slots_for(day, NOW)        # slot is free again
    b.add_callback("+86100", "Mei Lin", "asked about prices", urgent=True)
    assert b.open_callbacks()[0][3] == 1


def test_other_country_holidays():
    import holidays
    cn = holidays.country_holidays("CN", years=2027)
    from datetime import date
    assert date(2027, 2, 6) in cn   # Chinese New Year 2027 (holiday names differ between library versions)
