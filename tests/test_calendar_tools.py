from datetime import datetime, timedelta
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver import Context as MCPContext
from mcp.server.mcpserver.exceptions import ToolError

from conftest import FAKE_TOKEN, add
from gworkspace_mcp import context
from gworkspace_mcp.config import READ_WRITE_SCOPES, Account
from gworkspace_mcp.server import create_server

NY = "America/New_York"
ME = "me@llc.com"
GUEST = {"email": "bob@x.com", "responseStatus": "needsAction"}


def call(mcp, name, args):
    return anyio.run(mcp._tool_manager.call_tool, name, args, MCPContext(mcp_server=mcp))


class Google:
    def __init__(self):
        self.apis: dict[str, mock.MagicMock] = {}

    def __call__(self, api, version, **kwargs):
        return self.apis.setdefault(api, self._new(api))

    def _new(self, api):
        m = mock.MagicMock(name=api)
        if api == "calendar":
            m.calendars.return_value.get.return_value.execute.return_value = {"timeZone": NY}
        return m

    @property
    def cal(self):
        return self("calendar", "v3")

    @property
    def events(self):
        return self.cal.events.return_value

    def set_event(self, event):
        self.events.get.return_value.execute.return_value = event


def event(attendees=None, **extra):
    ev = {"id": "ev1", "summary": "Sync", "start": {"dateTime": "2026-12-03T14:00:00-05:00", "timeZone": NY},
          "end": {"dateTime": "2026-12-03T15:30:00-05:00", "timeZone": NY}}
    if attendees is not None:
        ev["attendees"] = attendees
    ev.update(extra)
    return ev


@pytest.fixture
def google(store):
    add(store, "llc", ME)
    store.save(Account("quiet", "quiet@llc.com", False,
                       {**FAKE_TOKEN, "scopes": READ_WRITE_SCOPES}, no_send=True))
    add(store, "ro", "ro@llc.com", read_only=True)
    g = Google()
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build", side_effect=g) as build:
        g.build = build
        g.mcp = create_server(store)
        yield g


def kwargs(m):
    return m.call_args.kwargs


# ---- read tools ------------------------------------------------------------------

def test_list_calendars(google):
    google.cal.calendarList.return_value.list.return_value.execute.return_value = {
        "items": [{"id": ME, "summary": "Me", "primary": True, "timeZone": NY, "accessRole": "owner",
                   "etag": "x"}]}
    out = call(google.mcp, "calendar_list_calendars", {"account": "llc"})
    assert out == [{"id": ME, "summary": "Me", "primary": True, "accessRole": "owner", "timeZone": NY}]


def test_list_events_defaults(google):
    google.events.list.return_value.execute.return_value = {
        "timeZone": NY, "items": [event()], "nextPageToken": "p2"}
    before = datetime.now().astimezone()
    out = call(google.mcp, "calendar_list_events", {"account": "llc"})
    kw = kwargs(google.events.list)
    t_min, t_max = datetime.fromisoformat(kw["timeMin"]), datetime.fromisoformat(kw["timeMax"])
    assert abs((t_min - before).total_seconds()) < 60
    assert t_max - t_min == timedelta(days=7)
    assert kw["calendarId"] == "primary" and kw["orderBy"] == "startTime" and kw["singleEvents"] is True
    assert kw["maxResults"] == 50 and kw["showDeleted"] is False
    assert "q" not in kw and "pageToken" not in kw
    assert out["nextPageToken"] == "p2"
    assert out["events"][0]["startLocal"] == "Thu 2026-12-03 14:00 EST"


def test_list_events_options(google):
    google.events.list.return_value.execute.return_value = {"items": []}
    call(google.mcp, "calendar_list_events", {"time_min": "2026-12-03", "time_max": "2026-12-04T09:00",
                                     "query": "standup", "max_results": 900, "single_events": False,
                                     "page_token": "p2", "account": "llc"})
    kw = kwargs(google.events.list)
    assert kw["timeMin"] == "2026-12-03T00:00:00-05:00" and kw["timeMax"] == "2026-12-04T09:00:00-05:00"
    assert kw["maxResults"] == 250 and kw["q"] == "standup" and kw["pageToken"] == "p2"
    assert "orderBy" not in kw


def test_calendar_zone_cached(google):
    google.set_event(event())
    call(google.mcp, "calendar_get_event", {"event_id": "ev1", "account": "llc"})
    call(google.mcp, "calendar_get_event", {"event_id": "ev1", "account": "llc"})
    assert google.cal.calendars.return_value.get.call_count == 1


def test_query_free_busy_reports_errors(google):
    google.cal.freebusy.return_value.query.return_value.execute.return_value = {"calendars": {
        "primary": {"busy": [{"start": "2026-12-03T15:00:00Z", "end": "2026-12-03T16:00:00Z"}]},
        "ann@x.com": {"errors": [{"domain": "global", "reason": "notFound"}], "busy": []}}}
    out = call(google.mcp, "calendar_free_busy", {"time_min": "2026-12-03", "time_max": "2026-12-04",
                                               "calendars": ["primary", "ann@x.com"], "account": "llc"})
    body = kwargs(google.cal.freebusy.return_value.query)["body"]
    assert body["items"] == [{"id": "primary"}, {"id": "ann@x.com"}] and body["timeZone"] == NY
    assert out["calendars"]["primary"]["busy"][0]["startLocal"] == "Thu 2026-12-03 10:00 EST"
    assert out["calendars"]["ann@x.com"]["errors"][0]["reason"] == "notFound"


def test_find_meeting_times(google):
    google.cal.freebusy.return_value.query.return_value.execute.return_value = {"calendars": {
        "primary": {"busy": [{"start": "2026-12-03T09:00:00-05:00", "end": "2026-12-03T10:10:00-05:00"}]},
        "bob@x.com": {"busy": [{"start": "2026-12-03T10:00:00-05:00", "end": "2026-12-03T16:00:00-05:00"}]},
        "ann@x.com": {"errors": [{"reason": "notFound"}]}}}
    out = call(google.mcp, "calendar_find_meeting_times", {
        "duration_minutes": 30, "attendees": ["bob@x.com", "ann@x.com", ME],
        "time_min": "2026-12-03T00:00", "time_max": "2026-12-04T00:00", "account": "llc"})
    items = kwargs(google.cal.freebusy.return_value.query)["body"]["items"]
    assert items == [{"id": "primary"}, {"id": "bob@x.com"}, {"id": "ann@x.com"}]
    assert [(s["start"], s["end"]) for s in out["slots"]] == [
        ("2026-12-03T16:00:00-05:00", "2026-12-03T17:00:00-05:00")]
    assert out["unreadable"] == [{"calendar": "ann@x.com", "reason": "notFound"}]
    assert "ann@x.com" in out["note"]


# ---- create ----------------------------------------------------------------------

def test_create_event_body_and_meet(google):
    google.events.insert.return_value.execute.return_value = event()
    out = call(google.mcp, "calendar_create_event", {
        "summary": "Plan", "start": "2026-12-03T14:00", "attendees": ["bob@x.com"],
        "optional_attendees": ["ann@x.com"], "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO"],
        "reminders_minutes": [10], "add_google_meet": True, "show_as_busy": False, "account": "llc"})
    kw = kwargs(google.events.insert)
    body = kw["body"]
    assert body["start"] == {"dateTime": "2026-12-03T14:00:00-05:00", "timeZone": NY}
    assert body["end"] == {"dateTime": "2026-12-03T15:00:00-05:00", "timeZone": NY}
    assert body["attendees"] == [{"email": "bob@x.com"}, {"email": "ann@x.com", "optional": True}]
    assert body["reminders"] == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 10}]}
    assert body["transparency"] == "transparent"
    req = body["conferenceData"]["createRequest"]
    assert req["conferenceSolutionKey"] == {"type": "hangoutsMeet"} and len(req["requestId"]) == 32
    assert kw["conferenceDataVersion"] == 1 and kw["sendUpdates"] == "all"
    assert out["sendUpdates"] == "all"


def test_create_all_day_no_guests(google):
    google.events.insert.return_value.execute.return_value = event()
    call(google.mcp, "calendar_create_event", {"summary": "Off", "start": "2026-12-03", "reminders_minutes": [],
                                      "account": "llc"})
    kw = kwargs(google.events.insert)
    assert kw["body"]["start"] == {"date": "2026-12-03"} and kw["body"]["end"] == {"date": "2026-12-04"}
    assert kw["body"]["reminders"] == {"useDefault": False, "overrides": []}
    assert kw["sendUpdates"] == "none" and "conferenceDataVersion" not in kw


def test_create_invalid_send_updates(google):
    with pytest.raises(ToolError, match="send_updates must be one of"):
        call(google.mcp, "calendar_create_event", {"summary": "x", "start": "2026-12-03", "send_updates": "loud",
                                          "account": "llc"})


# ---- no-send and read-only -------------------------------------------------------

WRITE_CALLS = {
    "calendar_create_event": {"summary": "x", "start": "2026-12-03T10:00", "attendees": ["bob@x.com"]},
    "calendar_update_event": {"event_id": "ev1", "summary": "y", "send_updates": "all"},
    "calendar_delete_event": {"event_id": "ev1", "send_updates": "externalOnly"},
    "calendar_respond": {"event_id": "ev1", "response": "accepted"},
    "calendar_move_event": {"event_id": "ev1", "destination_calendar_id": "other", "send_updates": "all"},
}


@pytest.mark.parametrize("name", WRITE_CALLS)
def test_no_send_refuses_before_build(google, name):
    with pytest.raises(ToolError) as err:
        call(google.mcp, name, {**WRITE_CALLS[name], "account": "quiet"})
    msg = str(err.value)
    assert "no-send" in msg and 'send_updates="none"' in msg and "ask the user" in msg
    google.build.assert_not_called()


@pytest.mark.parametrize("name", ["calendar_update_event", "calendar_delete_event", "calendar_move_event"])
def test_no_send_default_with_guests_refuses_before_write(google, name):
    google.set_event(event([GUEST]))
    args = {k: v for k, v in WRITE_CALLS[name].items() if k != "send_updates"}
    with pytest.raises(ToolError, match='send_updates="none"'):
        call(google.mcp, name, {**args, "account": "quiet"})
    google.events.patch.assert_not_called()
    google.events.delete.assert_not_called()
    google.events.move.assert_not_called()


@pytest.mark.parametrize("name", WRITE_CALLS)
def test_no_send_succeeds_with_none(google, name):
    google.set_event(event([{"email": "quiet@llc.com", "self": True}, GUEST]))
    for m in ("insert", "patch", "move"):
        getattr(google.events, m).return_value.execute.return_value = event()
    call(google.mcp, name, {**WRITE_CALLS[name], "send_updates": "none", "account": "quiet"})
    method = {"calendar_create_event": "insert", "calendar_update_event": "patch", "calendar_delete_event": "delete",
              "calendar_respond": "patch", "calendar_move_event": "move"}[name]
    assert kwargs(getattr(google.events, method))["sendUpdates"] == "none"


def test_no_send_default_without_guests_succeeds(google):
    google.set_event(event())
    call(google.mcp, "calendar_delete_event", {"event_id": "ev1", "account": "quiet"})
    assert kwargs(google.events.delete)["sendUpdates"] == "none"


@pytest.mark.parametrize("name", [*WRITE_CALLS, "calendar_quick_add"])
def test_read_only_refuses_writes(google, name):
    args = WRITE_CALLS.get(name, {"text": "Lunch tomorrow"})
    with pytest.raises(ToolError, match="read-only"):
        call(google.mcp, name, {**args, "send_updates": "none", "account": "ro"} if name != "calendar_quick_add"
             else {**args, "account": "ro"})
    google.build.assert_not_called()


# ---- update ----------------------------------------------------------------------

def test_update_only_given_fields(google):
    google.set_event(event())
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_update_event", {"event_id": "ev1", "summary": "New", "location": "Room 4",
                                      "account": "llc"})
    kw = kwargs(google.events.patch)
    assert kw["body"] == {"summary": "New", "location": "Room 4"}
    assert kw["eventId"] == "ev1" and kw["sendUpdates"] == "none" and "conferenceDataVersion" not in kw


def test_update_merges_attendees_and_defaults_to_all(google):
    google.set_event(event([{"email": ME, "self": True}, {"email": "a@x.com", "responseStatus": "accepted"},
                            {"email": "b@x.com"}]))
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_update_event", {"event_id": "ev1", "add_attendees": ["c@x.com"],
                                      "remove_attendees": ["b@x.com"], "account": "llc"})
    kw = kwargs(google.events.patch)
    assert kw["body"] == {"attendees": [{"email": ME, "self": True},
                                        {"email": "a@x.com", "responseStatus": "accepted"},
                                        {"email": "c@x.com"}]}
    assert kw["sendUpdates"] == "all"


def test_update_moving_start_keeps_duration(google):
    google.set_event(event())
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_update_event", {"event_id": "ev1", "start": "2026-12-04T09:00", "account": "llc"})
    body = kwargs(google.events.patch)["body"]
    assert body == {"start": {"dateTime": "2026-12-04T09:00:00-05:00", "timeZone": NY},
                    "end": {"dateTime": "2026-12-04T10:30:00-05:00", "timeZone": NY}}


def test_update_timed_to_all_day_clears_datetime(google):
    google.set_event(event())
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_update_event", {"event_id": "ev1", "start": "2026-12-04", "account": "llc"})
    body = kwargs(google.events.patch)["body"]
    assert body["start"] == {"date": "2026-12-04", "dateTime": None, "timeZone": None}
    assert body["end"] == {"date": "2026-12-05", "dateTime": None, "timeZone": None}


def test_update_series_uses_master(google):
    instance = event(id="ev1_20261203T190000Z", recurringEventId="master1")
    master = event(id="master1", recurrence=["RRULE:FREQ=WEEKLY"])
    google.events.get.return_value.execute.side_effect = [instance, master]
    google.events.patch.return_value.execute.return_value = master
    call(google.mcp, "calendar_update_event", {"event_id": "ev1_20261203T190000Z", "summary": "All",
                                      "scope": "series", "account": "llc"})
    assert google.events.get.call_args_list[1].kwargs["eventId"] == "master1"
    assert kwargs(google.events.patch)["eventId"] == "master1"


def test_update_series_on_single_event_fails(google):
    google.set_event(event())
    with pytest.raises(ToolError, match="not recurring"):
        call(google.mcp, "calendar_update_event", {"event_id": "ev1", "summary": "x", "scope": "series",
                                          "account": "llc"})


def test_update_nothing_to_change(google):
    google.set_event(event())
    with pytest.raises(ToolError, match="Nothing to change"):
        call(google.mcp, "calendar_update_event", {"event_id": "ev1", "account": "llc"})
    google.events.patch.assert_not_called()


def test_update_adds_meet(google):
    google.set_event(event())
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_update_event", {"event_id": "ev1", "add_google_meet": True, "account": "llc"})
    kw = kwargs(google.events.patch)
    assert "createRequest" in kw["body"]["conferenceData"] and kw["conferenceDataVersion"] == 1


# ---- respond, delete, quick add, move ---------------------------------------------

def test_respond_patches_only_self(google):
    others = [{"email": "bob@x.com", "responseStatus": "accepted", "organizer": True},
              {"email": "ann@x.com", "responseStatus": "declined"}]
    google.set_event(event([others[0], {"email": ME, "self": True, "responseStatus": "needsAction"}, others[1]]))
    google.events.patch.return_value.execute.return_value = event()
    call(google.mcp, "calendar_respond", {"event_id": "ev1", "response": "tentative", "comment": "maybe",
                                          "account": "llc"})
    kw = kwargs(google.events.patch)
    assert list(kw["body"]) == ["attendees"]
    assert kw["body"]["attendees"] == [
        others[0], {"email": ME, "self": True, "responseStatus": "tentative", "comment": "maybe"}, others[1]]
    assert kw["sendUpdates"] == "all"


def test_respond_not_attendee(google):
    google.set_event(event([GUEST]))
    with pytest.raises(ToolError, match="not an attendee"):
        call(google.mcp, "calendar_respond", {"event_id": "ev1", "response": "accepted", "account": "llc"})


def test_respond_bad_response(google):
    with pytest.raises(ToolError, match="response must be one of"):
        call(google.mcp, "calendar_respond", {"event_id": "ev1", "response": "yes", "account": "llc"})


def test_delete_default_with_guests(google):
    google.set_event(event([GUEST]))
    out = call(google.mcp, "calendar_delete_event", {"event_id": "ev1", "account": "llc"})
    assert kwargs(google.events.delete)["sendUpdates"] == "all" and out["sendUpdates"] == "all"


def test_quick_add_never_sends(google):
    google.events.quickAdd.return_value.execute.return_value = event()
    call(google.mcp, "calendar_quick_add", {"text": "Lunch tomorrow noon", "account": "quiet"})
    assert kwargs(google.events.quickAdd)["sendUpdates"] == "none"


def test_move_event(google):
    google.events.move.return_value.execute.return_value = event()
    call(google.mcp, "calendar_move_event", {"event_id": "ev1", "destination_calendar_id": "team@group",
                                    "send_updates": "none", "account": "llc"})
    kw = kwargs(google.events.move)
    assert kw["destination"] == "team@group" and kw["calendarId"] == "primary"
    google.events.get.assert_not_called()


# ---- review fixes ------------------------------------------------------------------

def test_list_events_future_min_sets_max_a_week_later(google):
    google.events.list.return_value.execute.return_value = {"items": []}
    call(google.mcp, "calendar_list_events", {"time_min": "2027-06-01", "account": "llc"})
    kw = kwargs(google.events.list)
    assert kw["timeMin"] == "2027-06-01T00:00:00-04:00"
    assert kw["timeMax"] == "2027-06-08T00:00:00-04:00"


@pytest.mark.parametrize("t_max", ["2026-12-03", "2026-12-02T10:00"])
def test_list_events_max_not_after_min_refused(google, t_max):
    with pytest.raises(ToolError, match="must be after time_min"):
        call(google.mcp, "calendar_list_events", {"time_min": "2026-12-03", "time_max": t_max,
                                                 "account": "llc"})
    google.events.list.assert_not_called()


def test_find_meeting_times_free_minutes_on_fall_back_day(google):
    google.cal.freebusy.return_value.query.return_value.execute.return_value = {
        "calendars": {"primary": {"busy": []}}}
    out = call(google.mcp, "calendar_find_meeting_times", {
        "duration_minutes": 30, "attendees": [], "time_min": "2026-11-01", "time_max": "2026-11-02",
        "working_hours_start": "00:00", "working_hours_end": "23:59", "include_weekends": True,
        "account": "llc"})
    assert out["slots"][0]["freeMinutes"] == 24 * 60 + 59


def recurring(start, end, **extra):
    return {"start": {**start, "timeZone": NY} if "dateTime" in start else start,
            "end": {**end, "timeZone": NY} if "dateTime" in end else end, **extra}


INSTANCE = recurring({"dateTime": "2026-12-07T10:00:00-05:00"}, {"dateTime": "2026-12-07T11:00:00-05:00"},
                     id="s_20261207T150000Z", recurringEventId="s")
MASTER = recurring({"dateTime": "2026-01-05T10:00:00-05:00"}, {"dateTime": "2026-01-05T11:00:00-05:00"},
                   id="s", recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO"])


def series_patch(google, instance, master, **args):
    google.events.get.return_value.execute.side_effect = [instance, master]
    google.events.patch.return_value.execute.return_value = master
    call(google.mcp, "calendar_update_event", {"event_id": instance["id"], "scope": "series",
                                              "send_updates": "none", "account": "llc", **args})
    assert kwargs(google.events.patch)["eventId"] == master["id"]
    return kwargs(google.events.patch)["body"]


def test_series_move_from_instance_keeps_master_date(google):
    body = series_patch(google, INSTANCE, MASTER, start="2026-12-07T14:00")
    assert body["start"]["dateTime"] == "2026-01-05T14:00:00-05:00"
    assert body["end"]["dateTime"] == "2026-01-05T15:00:00-05:00"


def test_series_move_from_instance_by_a_day(google):
    body = series_patch(google, INSTANCE, MASTER, start="2026-12-08T10:00")
    assert body["start"]["dateTime"] == "2026-01-06T10:00:00-05:00"
    assert body["end"]["dateTime"] == "2026-01-06T11:00:00-05:00"


def test_series_move_from_instance_across_dst(google):
    summer = recurring({"dateTime": "2026-07-06T10:00:00-04:00"}, {"dateTime": "2026-07-06T11:00:00-04:00"},
                       id="s", recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO"])
    body = series_patch(google, INSTANCE, summer, start="2026-12-07T14:00")
    assert body["start"]["dateTime"] == "2026-07-06T14:00:00-04:00"
    assert body["end"]["dateTime"] == "2026-07-06T15:00:00-04:00"


def test_series_end_only_from_instance(google):
    body = series_patch(google, INSTANCE, MASTER, end="2026-12-07T11:30")
    assert "start" not in body
    assert body["end"]["dateTime"] == "2026-01-05T11:30:00-05:00"


def test_series_timed_to_all_day_from_instance(google):
    body = series_patch(google, INSTANCE, MASTER, start="2026-12-07")
    assert body["start"] == {"date": "2026-01-05", "dateTime": None, "timeZone": None}
    assert body["end"] == {"date": "2026-01-06", "dateTime": None, "timeZone": None}


def test_series_all_day_shift_from_instance(google):
    inst = recurring({"date": "2026-12-07"}, {"date": "2026-12-08"}, id="a_20261207", recurringEventId="a")
    master = recurring({"date": "2026-01-05"}, {"date": "2026-01-06"}, id="a",
                       recurrence=["RRULE:FREQ=WEEKLY"])
    body = series_patch(google, inst, master, start="2026-12-09")
    assert body["start"] == {"date": "2026-01-07"} and body["end"] == {"date": "2026-01-08"}


def test_series_on_master_id_uses_given_times(google):
    google.set_event(MASTER)
    google.events.patch.return_value.execute.return_value = MASTER
    call(google.mcp, "calendar_update_event", {"event_id": "s", "scope": "series", "start": "2026-01-05T14:00",
                                              "send_updates": "none", "account": "llc"})
    assert kwargs(google.events.patch)["body"]["start"]["dateTime"] == "2026-01-05T14:00:00-05:00"


def test_scope_this_on_series_master_refused(google):
    google.set_event(MASTER)
    with pytest.raises(ToolError, match="single_events=True"):
        call(google.mcp, "calendar_update_event", {"event_id": "s", "summary": "x", "account": "llc"})
    google.events.patch.assert_not_called()
