from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from gworkspace_mcp.tools import calendar_events as ce
from gworkspace_mcp.tools import calendar_time as ct

NY = "America/New_York"
TZ = ZoneInfo(NY)


# ---- parsing ---------------------------------------------------------------------

def test_aware_time_keeps_offset():
    p = ct.parse_point("2026-12-03T14:00:00-05:00", None)
    assert p == datetime(2026, 12, 3, 19, 0, tzinfo=ZoneInfo("UTC"))
    assert p.utcoffset() == timedelta(hours=-5)


def test_zulu_time():
    assert ct.parse_point("2026-12-03T14:00:00Z", None).utcoffset() == timedelta(0)


def test_naive_time_uses_zone():
    p = ct.parse_point("2026-12-03T14:00", NY)
    assert p.isoformat() == "2026-12-03T14:00:00-05:00"
    assert ct.is_naive("2026-12-03T14:00") and not ct.is_naive("2026-12-03T14:00Z")


def test_naive_time_without_zone_fails():
    with pytest.raises(ValueError, match="no offset"):
        ct.parse_point("2026-12-03T14:00", None)


def test_date_only():
    assert ct.parse_point("2026-12-03", NY) == date(2026, 12, 3)
    assert not ct.is_naive("2026-12-03")


@pytest.mark.parametrize("bad", ["tomorrow", "2026-13-01", "2026-12-03T25:00"])
def test_bad_times(bad):
    with pytest.raises(ValueError):
        ct.parse_point(bad, NY)


def test_unknown_zone():
    with pytest.raises(ValueError, match="Unknown time zone"):
        ct.parse_point("2026-12-03T14:00", "Mars/Olympus")


# ---- event ranges ----------------------------------------------------------------

def test_all_day_end_defaults_to_next_day():
    assert ct.event_range("2026-12-03", None, NY) == ({"date": "2026-12-03"}, {"date": "2026-12-04"})


def test_all_day_explicit_exclusive_end():
    assert ct.event_range("2026-12-03", "2026-12-06", NY)[1] == {"date": "2026-12-06"}


def test_timed_default_one_hour_with_zone():
    s, e = ct.event_range("2026-12-03T14:00", None, NY)
    assert s == {"dateTime": "2026-12-03T14:00:00-05:00", "timeZone": NY}
    assert e == {"dateTime": "2026-12-03T15:00:00-05:00", "timeZone": NY}


def test_mixed_kinds_and_reversed_rejected():
    with pytest.raises(ValueError, match="both"):
        ct.event_range("2026-12-03", "2026-12-03T15:00", NY)
    with pytest.raises(ValueError, match="after start"):
        ct.event_range("2026-12-03T15:00", "2026-12-03T14:00", NY)
    with pytest.raises(ValueError, match="after start"):
        ct.event_range("2026-12-03", "2026-12-03", NY)


def test_dst_spring_forward_offsets_and_duration():
    assert ct.parse_point("2026-03-07T09:00", NY).isoformat().endswith("-05:00")
    assert ct.parse_point("2026-03-09T09:00", NY).isoformat().endswith("-04:00")
    # 01:30 EST plus one elapsed hour is 03:30 EDT on 2026-03-08.
    s, e = ct.event_range("2026-03-08T01:30", None, NY)
    assert s["dateTime"] == "2026-03-08T01:30:00-05:00"
    assert e["dateTime"] == "2026-03-08T03:30:00-04:00"


def test_dst_fall_back_duration():
    start = ct.parse_point("2026-11-01T00:30", NY)
    end = ct.add_duration(start, timedelta(hours=2))
    assert end.isoformat() == "2026-11-01T01:30:00-05:00"


def test_to_rfc3339_date_is_local_midnight():
    assert ct.to_rfc3339("2026-12-03", NY) == "2026-12-03T00:00:00-05:00"
    assert ct.to_rfc3339("2026-12-03T10:00Z", NY) == "2026-12-03T10:00:00+00:00"


def test_local_string():
    assert ct.local_string({"dateTime": "2026-12-03T19:00:00Z"}, NY) == "Thu 2026-12-03 14:00 EST"
    assert ct.local_string({"date": "2026-12-03"}, NY) == "2026-12-03"
    assert ct.local_string(None, NY) is None


def test_stdlib_calendar_module_is_not_shadowed():
    import calendar as stdcal

    from gworkspace_mcp.tools import calendar as ours
    assert hasattr(stdcal, "monthrange") and not hasattr(ours, "monthrange")
    assert hasattr(ours, "register")


# ---- free slots ------------------------------------------------------------------

def nyt(day, hh, mm=0):
    return datetime(2026, 12, day, hh, mm, tzinfo=TZ)


def slots(busy, start, end, minutes=30, **kw):
    out = ct.find_free_slots(busy, start, end, NY, timedelta(minutes=minutes), **kw)
    return [(s.strftime("%d %H:%M"), e.strftime("%d %H:%M")) for s, e in out]


def test_merge_overlapping_busy():
    busy = [(nyt(3, 10), nyt(3, 11)), (nyt(3, 10, 30), nyt(3, 12)), (nyt(3, 12), nyt(3, 13)),
            (nyt(3, 15), nyt(3, 16))]
    assert ct.merge_busy(busy) == [(nyt(3, 10), nyt(3, 13)), (nyt(3, 15), nyt(3, 16))]


def test_gaps_inside_working_hours_with_overlaps():
    busy = [(nyt(3, 10), nyt(3, 11)), (nyt(3, 10, 30), nyt(3, 12)), (nyt(3, 15), nyt(3, 16, 50))]
    # Thursday 2026-12-03, window covers the whole day.
    assert slots(busy, nyt(3, 0), nyt(4, 0)) == [
        ("03 09:00", "03 10:00"), ("03 12:00", "03 15:00")]


def test_alignment_to_15_minutes_and_short_gaps_dropped():
    busy = [(nyt(3, 9), nyt(3, 9, 7)), (nyt(3, 9, 40), nyt(3, 16, 50))]
    # 09:07 rounds up to 09:15, leaving 25 minutes before 09:40, too short for 30.
    assert slots(busy, nyt(3, 0), nyt(4, 0)) == []
    assert slots(busy, nyt(3, 0), nyt(4, 0), minutes=25) == [("03 09:15", "03 09:40")]
    # 16:50 rounds up to 17:00, the end of working hours.
    assert slots(busy, nyt(3, 0), nyt(4, 0), minutes=5) == [("03 09:15", "03 09:40")]


def test_window_start_mid_day_aligned():
    assert slots([], nyt(3, 13, 2), nyt(3, 15)) == [("03 13:15", "03 15:00")]


def test_weekends_skipped_unless_included():
    # 2026-12-05 is a Saturday, 2026-12-06 a Sunday.
    assert slots([], nyt(5, 0), nyt(7, 0), minutes=60) == []
    assert slots([], nyt(5, 0), nyt(7, 0), minutes=60, include_weekends=True) == [
        ("05 09:00", "05 17:00"), ("06 09:00", "06 17:00")]


def test_custom_working_hours_and_max_results():
    got = slots([], nyt(1, 0), nyt(4, 0), minutes=60, work_start=time(8), work_end=time(10), max_results=2)
    assert got == [("01 08:00", "01 10:00"), ("02 08:00", "02 10:00")]


def test_busy_given_in_utc():
    utc = ZoneInfo("UTC")
    busy = [(datetime(2026, 12, 3, 14, tzinfo=utc), datetime(2026, 12, 3, 21, tzinfo=utc))]
    assert slots(busy, nyt(3, 0), nyt(4, 0)) == [("03 16:00", "03 17:00")]


def test_bad_inputs():
    with pytest.raises(ValueError):
        ct.find_free_slots([], nyt(3, 0), nyt(4, 0), NY, timedelta(0))
    with pytest.raises(ValueError):
        ct.find_free_slots([], nyt(3, 0), nyt(4, 0), NY, timedelta(minutes=30), time(17), time(9))
    with pytest.raises(ValueError):
        ct.parse_clock("9am")


# ---- send_updates and attendee helpers -------------------------------------------

ME = "me@llc.com"


@pytest.mark.parametrize("attendees,expected", [
    (None, "none"),
    ([], "none"),
    ([{"email": ME}], "none"),
    ([{"email": "ME@llc.com"}], "none"),
    ([{"email": "x@y.com", "self": True}], "none"),
    ([{"email": "room@resource.calendar.google.com", "resource": True}], "none"),
    ([{"email": ME}, {"email": "bob@x.com"}], "all"),
])
def test_send_updates_default(attendees, expected):
    assert ce.resolve_send_updates(None, attendees, ME) == expected


@pytest.mark.parametrize("value", ["all", "externalOnly", "none"])
def test_send_updates_explicit(value):
    assert ce.resolve_send_updates(value, [{"email": "bob@x.com"}], ME) == value


def test_send_updates_invalid():
    with pytest.raises(ValueError, match="send_updates must be one of"):
        ce.resolve_send_updates("everyone", None, ME)


def test_merge_attendees():
    cur = [{"email": "a@x.com", "responseStatus": "accepted"}, {"email": "b@x.com"}]
    out = ce.merge_attendees(cur, ["c@x.com", "A@x.com"], ["b@x.com"])
    assert out == [{"email": "a@x.com", "responseStatus": "accepted"}, {"email": "c@x.com"}]
    with pytest.raises(ValueError, match="Not attendees"):
        ce.merge_attendees(cur, None, ["z@x.com"])


def test_reminders_body():
    assert ce.reminders_body(None) is None
    assert ce.reminders_body([]) == {"useDefault": False, "overrides": []}
    assert ce.reminders_body([10]) == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 10}]}


def test_compact_event():
    ev = {"id": "e1", "summary": "S", "start": {"dateTime": "2026-12-03T19:00:00Z"},
          "end": {"dateTime": "2026-12-03T20:00:00Z"}, "description": "d" * 3000,
          "organizer": {"email": "bob@x.com"}, "status": "confirmed",
          "attendees": [{"email": ME, "self": True, "responseStatus": "needsAction", "displayName": "Me"},
                        {"email": "bob@x.com", "responseStatus": "accepted", "organizer": True}],
          "conferenceData": {"entryPoints": [{"entryPointType": "phone", "uri": "tel:1"},
                                             {"entryPointType": "video", "uri": "https://meet/x"}]},
          "htmlLink": "https://cal/x"}
    out = ce.compact_event(ev, NY, ME)
    assert out["startLocal"] == "Thu 2026-12-03 14:00 EST" and out["allDay"] is False
    assert out["myResponseStatus"] == "needsAction" and out["organizer"] == "bob@x.com"
    assert out["attendees"][0] == {"email": ME, "responseStatus": "needsAction", "self": True}
    assert out["conference"] == "https://meet/x"
    assert len(out["description"]) < 2100 and out["description"].endswith("[truncated]")
    assert ce.compact_event({"id": "a", "start": {"date": "2026-12-03"}, "end": {"date": "2026-12-04"},
                             "hangoutLink": "https://meet/h"}, NY, ME)["allDay"] is True


# ---- DST-correct lengths ---------------------------------------------------------

def test_elapsed_counts_real_time_across_dst():
    assert ct.elapsed(datetime(2026, 11, 1, 0, 0, tzinfo=TZ), datetime(2026, 11, 2, 0, 0, tzinfo=TZ)) \
        == timedelta(hours=25)
    assert ct.elapsed(datetime(2026, 3, 8, 0, 0, tzinfo=TZ), datetime(2026, 3, 9, 0, 0, tzinfo=TZ)) \
        == timedelta(hours=23)


def _whole_day(day, minutes):
    start = datetime.combine(day, time(), TZ)
    return ct.find_free_slots([], start, start + timedelta(days=1), NY, timedelta(minutes=minutes),
                              time(0), time(23, 59), include_weekends=True, max_results=5)


def test_free_slot_length_on_fall_back_day():
    # 2026-11-01 00:00 to 23:59 on the New York clock is 24 h 59 min of real time.
    out = _whole_day(date(2026, 11, 1), 24 * 60 + 30)
    assert len(out) == 1
    assert ct.elapsed(*out[0]) == timedelta(hours=24, minutes=59)


def test_free_slot_length_on_spring_forward_day():
    # 2026-03-08 00:00 to 23:59 on the New York clock is only 22 h 59 min of real time.
    assert _whole_day(date(2026, 3, 8), 23 * 60 + 30) == []
    out = _whole_day(date(2026, 3, 8), 22 * 60 + 30)
    assert ct.elapsed(*out[0]) == timedelta(hours=22, minutes=59)


# ---- shifting a series master by an instance edit ---------------------------------

def test_shift_like_keeps_base_date():
    new = ct.parse_point("2026-12-07T14:00", NY)
    old = ct.parse_point("2026-12-07T10:00", NY)
    base = ct.parse_point("2026-07-06T10:00", NY)  # EDT, while the instance is EST
    assert ct.shift_like(new, old, base, NY).isoformat() == "2026-07-06T14:00:00-04:00"


def test_shift_like_between_all_day_and_timed():
    assert ct.shift_like(date(2026, 12, 8), ct.parse_point("2026-12-07T10:00", NY),
                         ct.parse_point("2026-01-05T10:00", NY), NY) == date(2026, 1, 6)
    assert ct.shift_like(ct.parse_point("2026-12-07T09:00", NY), date(2026, 12, 7), date(2026, 1, 5),
                         NY).isoformat() == "2026-01-05T09:00:00-05:00"
    assert ct.shift_like(date(2026, 12, 9), date(2026, 12, 7), date(2026, 1, 5), NY) == date(2026, 1, 7)
