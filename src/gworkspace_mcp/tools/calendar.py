"""Google Calendar tools: list calendars and events, check free/busy, find meeting times,
and create, update, delete, answer and move events. See gworkspace_mcp/context.py before adding one.

Calendar emails guests when a change uses sendUpdates 'all' or 'externalOnly', so every
tool here treats a send_updates other than 'none' as sending and calls ctx.require_send.
"""

import uuid
from datetime import UTC, datetime, timedelta

from ..config import ConfigError
from . import calendar_events as ce
from . import calendar_time as ct

CALENDAR_FIELDS = "id,summary,primary,accessRole,timeZone,backgroundColor,selected"
MAX_EVENTS = 250



def register(mcp, ctx):
    zones: dict[tuple[str, str], str] = {}

    def calendar_zone(acct, calendar_id: str) -> str:
        """Return the calendar's time zone from calendars.get, cached per account and calendar."""
        key = (acct.label, calendar_id)
        if key not in zones:
            cal = ctx.service(acct, "calendar").calendars().get(calendarId=calendar_id).execute()
            zones[key] = cal.get("timeZone") or "UTC"
        return zones[key]

    def require_send(acct, effective: str) -> None:
        """Refuse a change that emails guests on a no-send or read-only account."""
        if effective == "none":
            return
        try:
            ctx.require_send(acct)
        except ConfigError as e:
            if acct.read_only:
                raise
            raise ConfigError(
                f"Account '{acct.label}' is set to no-send, and this change would email the guests "
                f"(send_updates='{effective}'). Retry with send_updates=\"none\" to make the change "
                "without emailing anyone (the guests will not be notified), or ask the user whether "
                f"they want the guests emailed. {e}"
            ) from None

    def events_api(acct):
        return ctx.service(acct, "calendar").events()

    @ctx.tool(mcp)
    def calendar_list_calendars(account: str | None = None) -> list[dict]:
        """List the calendars in the account's calendar list (its own, shared and subscribed ones).

        Returns id, summary, primary, accessRole, timeZone, backgroundColor and selected.
        Pass an id as calendar_id to the other calendar tools. `account` is a label or
        email from accounts_list.
        """
        acct = ctx.account(account)
        svc = ctx.service(acct, "calendar")
        out, token = [], None
        while True:
            resp = svc.calendarList().list(pageToken=token, maxResults=250,
                                           fields=f"nextPageToken,items({CALENDAR_FIELDS})").execute()
            for item in resp.get("items", []):
                out.append({k: item[k] for k in CALENDAR_FIELDS.split(",") if k in item})
                if item.get("timeZone"):
                    zones[(acct.label, item["id"])] = item["timeZone"]
                    if item.get("primary"):
                        zones[(acct.label, "primary")] = item["timeZone"]
            token = resp.get("nextPageToken")
            if not token:
                return out

    @ctx.tool(mcp)
    def calendar_list_events(calendar_id: str = "primary", time_min: str | None = None,
                    time_max: str | None = None, query: str | None = None, max_results: int = 50,
                    page_token: str | None = None, single_events: bool = True,
                    show_deleted: bool = False, account: str | None = None) -> dict:
        """List calendar events on a calendar between time_min and time_max (default: now to 7 days from now).

        time_min defaults to now. time_max defaults to 7 days after time_min, and must
        be after time_min when both are given.

        Times are RFC 3339 date-times with an offset, date-times without one (read in the
        calendar's time zone), or plain dates (midnight in the calendar's time zone).
        `query` is free text matched against summary, description, location and attendees.
        single_events expands recurring events into instances ordered by start time. At
        most 250 events come back per call; pass nextPageToken as page_token for more.
        Event ids from here go to calendar_get_event, calendar_update_event,
        calendar_delete_event, calendar_respond and calendar_move_event. Each event has start and end as Google gives them plus
        startLocal and endLocal in the calendar's time zone. `account` is a label or
        email from accounts_list.
        """
        acct = ctx.account(account)
        zone = calendar_zone(acct, calendar_id)
        lo = ct.to_rfc3339(time_min, zone) if time_min else datetime.now(UTC).isoformat()
        hi = ct.to_rfc3339(time_max, zone) if time_max else (datetime.fromisoformat(lo)
                                                            + timedelta(days=7)).isoformat()
        if datetime.fromisoformat(hi) <= datetime.fromisoformat(lo):
            raise ValueError(f"time_max ({hi}) must be after time_min ({lo}).")
        params = {
            "calendarId": calendar_id,
            "timeMin": lo,
            "timeMax": hi,
            "maxResults": max(1, min(int(max_results), MAX_EVENTS)),
            "singleEvents": single_events,
            "showDeleted": show_deleted,
        }
        if single_events:
            params["orderBy"] = "startTime"
        if query:
            params["q"] = query
        if page_token:
            params["pageToken"] = page_token
        resp = events_api(acct).list(**params).execute()
        zone = resp.get("timeZone") or zone
        out = {"timeZone": zone,
               "events": [ce.compact_event(e, zone, acct.email) for e in resp.get("items", [])]}
        if resp.get("nextPageToken"):
            out["nextPageToken"] = resp["nextPageToken"]
        return out

    @ctx.tool(mcp)
    def calendar_get_event(event_id: str, calendar_id: str = "primary", account: str | None = None) -> dict:
        """Get one calendar event by id (from calendar_list_events), with attendees, conference link and recurrence.

        `account` is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        zone = calendar_zone(acct, calendar_id)
        event = events_api(acct).get(calendarId=calendar_id, eventId=event_id).execute()
        return ce.compact_event(event, zone, acct.email)

    def free_busy(acct, time_min: str, time_max: str, items: list[str], zone: str) -> dict:
        body = {"timeMin": ct.to_rfc3339(time_min, zone), "timeMax": ct.to_rfc3339(time_max, zone),
                "timeZone": zone, "items": [{"id": i} for i in items]}
        resp = ctx.service(acct, "calendar").freebusy().query(body=body).execute()
        cals = resp.get("calendars") or {}
        out = {}
        for i in items:
            entry = cals.get(i)
            if entry is None and i == "primary" and acct.email:
                entry = cals.get(acct.email)
            out[i] = entry or {"errors": [{"reason": "notReturned"}]}
        return out

    @ctx.tool(mcp)
    def calendar_free_busy(time_min: str, time_max: str, calendars: list[str] | None = None,
                        time_zone: str | None = None, account: str | None = None) -> dict:
        """Show busy blocks between time_min and time_max for calendars or people.

        `calendars` holds calendar ids or people's email addresses (default: the account's
        primary calendar). A calendar the account cannot read comes back with errors
        instead of busy blocks. Times are RFC 3339, or naive date-times and dates read in
        time_zone (an IANA name) or else the primary calendar's zone. `account` is a
        label or email from accounts_list.
        """
        acct = ctx.account(account)
        zone = time_zone or calendar_zone(acct, "primary")
        ct.zone_info(zone)
        result = free_busy(acct, time_min, time_max, calendars or ["primary"], zone)
        out = {}
        for cal_id, entry in result.items():
            item = {"busy": [{**b, "startLocal": ct.local_string({"dateTime": b["start"]}, zone),
                              "endLocal": ct.local_string({"dateTime": b["end"]}, zone)}
                             for b in entry.get("busy") or []]}
            if entry.get("errors"):
                item["errors"] = entry["errors"]
            out[cal_id] = item
        return {"timeZone": zone, "calendars": out}

    @ctx.tool(mcp)
    def calendar_find_meeting_times(duration_minutes: int, attendees: list[str], time_min: str, time_max: str,
                           working_hours_start: str = "09:00", working_hours_end: str = "17:00",
                           time_zone: str | None = None, include_weekends: bool = False,
                           max_results: int = 10, account: str | None = None) -> dict:
        """Find open calendar times when the account and attendees are all free for duration_minutes.

        Reads free/busy for the account's primary calendar and each attendee email, then
        returns free gaps of at least the duration inside working hours (HH:MM, in
        time_zone or else the primary calendar's zone) on weekdays (and weekends when
        include_weekends is set). Each gap starts on a 15-minute boundary and may run
        longer than the duration. Attendees whose calendars cannot be read are listed in
        `unreadable`, and the slots ignore their schedules. `account` is a label or email
        from accounts_list.
        """
        acct = ctx.account(account)
        zone = time_zone or calendar_zone(acct, "primary")
        tz = ct.zone_info(zone)
        work_start, work_end = ct.parse_clock(working_hours_start), ct.parse_clock(working_hours_end)
        if duration_minutes <= 0:
            raise ValueError("duration_minutes must be positive.")
        window_start = ct.parse_point(time_min, zone)
        window_end = ct.parse_point(time_max, zone)
        window_start, window_end = (p if isinstance(p, datetime) else datetime.combine(p, datetime.min.time(), tz)
                                    for p in (window_start, window_end))
        if window_end <= window_start:
            raise ValueError("time_max must be after time_min.")
        own = (acct.email or "").lower()
        people = []
        for a in attendees:
            a = a.strip()
            if a and a.lower() != own and a.lower() not in {p.lower() for p in people}:
                people.append(a)
        result = free_busy(acct, window_start.isoformat(), window_end.isoformat(), ["primary", *people], zone)
        if result["primary"].get("errors"):
            raise ValueError(f"Could not read the account's own free/busy: {result['primary']['errors']}.")
        busy, unreadable = [], []
        for cal_id, entry in result.items():
            if entry.get("errors"):
                unreadable.append({"calendar": cal_id,
                                   "reason": ", ".join(e.get("reason", "?") for e in entry["errors"])})
                continue
            busy += [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"]))
                     for b in entry.get("busy") or []]
        slots = ct.find_free_slots(busy, window_start, window_end, zone, timedelta(minutes=duration_minutes),
                                   work_start, work_end, include_weekends, max(1, int(max_results)))
        out = {"timeZone": zone, "durationMinutes": duration_minutes,
               "slots": [{"start": s.isoformat(), "end": e.isoformat(),
                          "startLocal": ct.local_string({"dateTime": s.isoformat()}, zone),
                          "endLocal": ct.local_string({"dateTime": e.isoformat()}, zone),
                          "freeMinutes": int(ct.elapsed(s, e).total_seconds() // 60)} for s, e in slots]}
        if unreadable:
            out["unreadable"] = unreadable
            out["note"] = ("These calendars could not be read, so the slots ignore their schedules: "
                           + ", ".join(u["calendar"] for u in unreadable) + ".")
        return out

    @ctx.tool(mcp, writes=True)
    def calendar_create_event(summary: str, start: str, end: str | None = None, calendar_id: str = "primary",
                     time_zone: str | None = None, description: str | None = None,
                     location: str | None = None, attendees: list[str] | None = None,
                     optional_attendees: list[str] | None = None, recurrence: list[str] | None = None,
                     reminders_minutes: list[int] | None = None, add_google_meet: bool = False,
                     color_id: str | None = None, visibility: str | None = None,
                     show_as_busy: bool = True, send_updates: str | None = None,
                     account: str | None = None) -> dict:
        """Create a calendar event.

        Times are RFC 3339 date-times with an offset (2026-12-03T14:00:00-05:00), date-times
        without one (2026-12-03T14:00, read in time_zone or else the calendar's zone), or
        plain dates (2026-12-03) for an all-day event, whose end date is exclusive. A timed
        event without an end lasts 1 hour, and an all-day one lasts 1 day. `recurrence`
        holds RRULE lines such as RRULE:FREQ=WEEKLY;BYDAY=MO. `reminders_minutes` sets
        popup reminders (an empty list turns them off, None keeps the calendar defaults).
        `visibility` is default, public, private or confidential. `show_as_busy=False`
        marks the time as free.

        Guests are emailed an invitation by default when there are any. send_updates is
        all, externalOnly or none, and defaults to all with guests and none without. A
        no-send account refuses any change that emails guests. If that happens, retry with
        send_updates="none" (the guests will not be emailed) or ask the user. `account`
        is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        guests = ce.new_attendees(attendees, optional_attendees)
        effective = ce.resolve_send_updates(send_updates, guests, acct.email)
        ce.check_choice("visibility", visibility, ce.VISIBILITIES)
        reminders = ce.reminders_body(reminders_minutes)
        require_send(acct, effective)
        cal_zone = calendar_zone(acct, calendar_id)
        zone = time_zone or cal_zone
        start_obj, end_obj = ct.event_range(start, end, zone)
        body = {"summary": summary, "start": start_obj, "end": end_obj,
                "transparency": "opaque" if show_as_busy else "transparent"}
        for key, value in (("description", description), ("location", location), ("colorId", color_id),
                           ("visibility", visibility), ("recurrence", recurrence),
                           ("reminders", reminders)):
            if value is not None:
                body[key] = value
        if guests:
            body["attendees"] = guests
        params = {"calendarId": calendar_id, "body": body, "sendUpdates": effective}
        if add_google_meet:
            body["conferenceData"] = ce.meet_request(uuid.uuid4().hex)
            params["conferenceDataVersion"] = 1
        event = events_api(acct).insert(**params).execute()
        return {**ce.compact_event(event, cal_zone, acct.email), "sendUpdates": effective}

    def event_zone(event: dict, fallback: str) -> str:
        return (event.get("start") or {}).get("timeZone") or fallback

    @ctx.tool(mcp, writes=True)
    def calendar_update_event(event_id: str, calendar_id: str = "primary", summary: str | None = None,
                     start: str | None = None, end: str | None = None, time_zone: str | None = None,
                     description: str | None = None, location: str | None = None,
                     add_attendees: list[str] | None = None, remove_attendees: list[str] | None = None,
                     recurrence: list[str] | None = None, reminders_minutes: list[int] | None = None,
                     add_google_meet: bool = False, color_id: str | None = None,
                     visibility: str | None = None, show_as_busy: bool | None = None,
                     send_updates: str | None = None, scope: str = "this",
                     account: str | None = None) -> dict:
        """Change fields of a calendar event (id from calendar_list_events). Only the fields you pass change.

        Times use the same formats as calendar_create_event (RFC 3339, naive date-times read in
        time_zone or the event's zone, or plain dates for all day). Moving start without
        an end keeps the event's length. add_attendees and remove_attendees edit the
        current guest list.

        For a recurring event, scope="this" changes only the instance named by event_id
        (an instance id from calendar_list_events with single_events=True). A
        series master id (an event with recurrence, as calendar_list_events returns with
        single_events=False) is refused with scope="this". scope="series" changes the
        whole series. When event_id is an instance and scope="series", start and end
        move the series by the change you made to that instance, measured on the wall
        clock: the master keeps its own first date, so moving an instance from 10:00
        to 14:00 the same day moves every occurrence to 14:00, and moving it one day
        later moves every occurrence one day later. Passing only end changes the end
        the same way and leaves the start alone. Switching between all day and timed
        keeps the master's dates and takes the time of day you gave.

        Guests are emailed about the change by default when the event has any. send_updates
        is all, externalOnly or none. A no-send account refuses any change that emails
        guests. If that happens, retry with send_updates="none" (the guests will not be
        emailed) or ask the user. `account` is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        ce.check_choice("scope", scope, ("this", "series"))
        ce.check_choice("send_updates", send_updates, ce.SEND_UPDATES)
        ce.check_choice("visibility", visibility, ce.VISIBILITIES)
        reminders = ce.reminders_body(reminders_minutes)
        if send_updates is not None:
            require_send(acct, send_updates)
        api = events_api(acct)
        event = api.get(calendarId=calendar_id, eventId=event_id).execute()
        target_id = event.get("id") or event_id
        instance = None
        if scope == "this" and event.get("recurrence"):
            raise ValueError(
                "This id is the series master of a recurring event, so scope='this' would change the whole "
                "series. Pass an instance id (from calendar_list_events with single_events=True) to change one "
                "occurrence, or use scope='series' to change them all.")
        if scope == "series":
            if event.get("recurringEventId"):
                instance = event
                target_id = event["recurringEventId"]
                event = api.get(calendarId=calendar_id, eventId=target_id).execute()
            elif not event.get("recurrence"):
                raise ValueError("This event is not recurring, so scope='series' does not apply. Use scope='this'.")
        cal_zone = calendar_zone(acct, calendar_id)
        zone = time_zone or event_zone(event, cal_zone)

        patch: dict = {}
        for key, value in (("summary", summary), ("description", description), ("location", location),
                           ("colorId", color_id), ("visibility", visibility), ("recurrence", recurrence),
                           ("reminders", reminders)):
            if value is not None:
                patch[key] = value
        if show_as_busy is not None:
            patch["transparency"] = "opaque" if show_as_busy else "transparent"
        if start is not None or end is not None:
            patch.update(moved_times(event, start, end, zone, time_zone, instance))
        if add_attendees or remove_attendees:
            patch["attendees"] = ce.merge_attendees(event.get("attendees"), add_attendees, remove_attendees)
        params = {}
        if add_google_meet and not ce.conference_uri(event):
            patch["conferenceData"] = ce.meet_request(uuid.uuid4().hex)
            params["conferenceDataVersion"] = 1
        if not patch:
            raise ValueError("Nothing to change. Pass at least one field to update.")
        effective = ce.resolve_send_updates(send_updates, patch.get("attendees", event.get("attendees")),
                                            acct.email)
        require_send(acct, effective)
        updated = api.patch(calendarId=calendar_id, eventId=target_id, body=patch,
                            sendUpdates=effective, **params).execute()
        return {**ce.compact_event(updated, cal_zone, acct.email), "sendUpdates": effective,
                "changed": sorted(patch)}

    def moved_times(event: dict, start: str | None, end: str | None, zone: str,
                    explicit_zone: str | None, instance: dict | None = None) -> dict:
        """Return the start and end patch for a move, keeping the length when only start is given.

        When instance is given, event is its series master and start and end are times
        for that instance. Each moves the master's matching time by the same change
        (see ct.shift_like), so the series keeps its first date.
        """
        old_start, old_end = ct.google_point(event["start"]), ct.google_point(event["end"])

        def target(value: str, key: str, old):
            point = ct.parse_point(value, zone)
            if instance is None:
                return point
            return ct.shift_like(point, ct.google_point(instance[key]), old, zone)

        new_start = target(start, "start", old_start) if start is not None else old_start
        if end is not None:
            new_end = target(end, "end", old_end)
        elif isinstance(new_start, datetime) == isinstance(old_start, datetime):
            length = ct.elapsed(old_start, old_end) if isinstance(old_start, datetime) else old_end - old_start
            new_end = ct.add_duration(new_start, length) if isinstance(new_start, datetime) else new_start + length
        elif isinstance(new_start, datetime):
            new_end = ct.add_duration(new_start, timedelta(hours=1))
        else:
            new_end = new_start + timedelta(days=1)
        ct.check_order(new_start, new_end)
        out = {}
        was_all_day = not isinstance(old_start, datetime)
        for key, point, changed in (("start", new_start, start is not None),
                                    ("end", new_end, True)):
            if not changed:
                continue
            keep_zone = explicit_zone or event[key].get("timeZone") or zone
            obj = ct.event_time(point, keep_zone if isinstance(point, datetime) else None)
            if was_all_day and isinstance(point, datetime):
                obj["date"] = None
            elif not was_all_day and not isinstance(point, datetime):
                obj["dateTime"] = None
                obj["timeZone"] = None
            out[key] = obj
        return out

    def existing_send_updates(acct, calendar_id: str, event_id: str, send_updates: str | None) -> str:
        """Resolve send_updates for a change to an existing event, fetching it only when needed."""
        ce.check_choice("send_updates", send_updates, ce.SEND_UPDATES)
        if send_updates is not None:
            require_send(acct, send_updates)
            return send_updates
        event = events_api(acct).get(calendarId=calendar_id, eventId=event_id).execute()
        effective = ce.resolve_send_updates(None, event.get("attendees"), acct.email)
        require_send(acct, effective)
        return effective

    @ctx.tool(mcp, writes=True)
    def calendar_delete_event(event_id: str, calendar_id: str = "primary", send_updates: str | None = None,
                     account: str | None = None) -> dict:
        """Delete a calendar event (id from calendar_list_events). For a recurring instance id, only that instance goes.

        Guests are emailed a cancellation by default when the event has any. send_updates
        is all, externalOnly or none. A no-send account refuses any change that emails
        guests. If that happens, retry with send_updates="none" (the guests will not be
        emailed) or ask the user. `account` is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        effective = existing_send_updates(acct, calendar_id, event_id, send_updates)
        api = events_api(acct)
        api.delete(calendarId=calendar_id, eventId=event_id, sendUpdates=effective).execute()
        return {"deleted": event_id, "calendarId": calendar_id, "sendUpdates": effective}

    @ctx.tool(mcp, writes=True)
    def calendar_respond(event_id: str, response: str, calendar_id: str = "primary",
                         comment: str | None = None, send_updates: str | None = None,
                         account: str | None = None) -> dict:
        """Answer a calendar invitation (id from calendar_list_events) with accepted, declined or tentative.

        Changes only the account's own response and optional comment. The organizer is
        emailed the answer by default (send_updates defaults to all). A no-send account
        refuses that. If that happens, retry with send_updates="none" (the organizer will
        not be emailed) or ask the user. `account` is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        ce.check_choice("response", response, ce.RESPONSES)
        effective = ce.resolve_send_updates(send_updates or "all", None, acct.email)
        require_send(acct, effective)
        api = events_api(acct)
        event = api.get(calendarId=calendar_id, eventId=event_id).execute()
        attendees = [dict(a) for a in event.get("attendees") or []]
        me = ce.self_attendee(attendees, acct.email)
        if me is None:
            raise ValueError(f"Account '{acct.label}' is not an attendee of this event, so it cannot respond.")
        me["responseStatus"] = response
        if comment is not None:
            me["comment"] = comment
        updated = api.patch(calendarId=calendar_id, eventId=event_id, body={"attendees": attendees},
                            sendUpdates=effective).execute()
        return {**ce.compact_event(updated, calendar_zone(acct, calendar_id), acct.email),
                "sendUpdates": effective}

    @ctx.tool(mcp, writes=True)
    def calendar_quick_add(text: str, calendar_id: str = "primary", account: str | None = None) -> dict:
        """Create a calendar event from a sentence such as "Lunch with Ana tomorrow 12:30pm at Cafe Rio".

        Google parses the text. It never emails invitations. `account` is a label or email
        from accounts_list.
        """
        acct = ctx.account(account)
        event = events_api(acct).quickAdd(calendarId=calendar_id, text=text, sendUpdates="none").execute()
        return ce.compact_event(event, calendar_zone(acct, calendar_id), acct.email)

    @ctx.tool(mcp, writes=True)
    def calendar_move_event(event_id: str, destination_calendar_id: str, calendar_id: str = "primary",
                   send_updates: str | None = None, account: str | None = None) -> dict:
        """Move a calendar event (id from calendar_list_events) to another calendar, changing its organizer calendar.

        Guests are emailed about the change by default when the event has any. send_updates
        is all, externalOnly or none. A no-send account refuses any change that emails
        guests. If that happens, retry with send_updates="none" (the guests will not be
        emailed) or ask the user. `account` is a label or email from accounts_list.
        """
        acct = ctx.account(account)
        effective = existing_send_updates(acct, calendar_id, event_id, send_updates)
        api = events_api(acct)
        event = api.move(calendarId=calendar_id, eventId=event_id, destination=destination_calendar_id,
                         sendUpdates=effective).execute()
        return {**ce.compact_event(event, calendar_zone(acct, destination_calendar_id), acct.email),
                "sendUpdates": effective}
