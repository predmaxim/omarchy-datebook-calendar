"""The CalDAV provider against recorded replies and a fake server; nothing goes on the network.

    python3 -B -m unittest discover -s tests -p '*_test.py'
"""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from omcal import auth, caldav, sync  # noqa: E402
from caldav_fixtures import (ALLDAY, CAL, EXPANDED, HOME, HOME_SET, OUTLOOK_ZONE, PRINCIPAL,  # noqa: E402
                             SERIES, SINGLE, TOK, FakeServer, etags, report)


def replies(*bodies):
    """A fake caldav.request answering with these bodies in order, recording the calls."""
    calls = []

    def fake(tok, method, path, body=None, headers=None):
        calls.append((method, path, dict(headers or {})))
        return 207, {}, bodies[len(calls) - 1].encode()
    fake.calls = calls
    return fake


class Requests(unittest.TestCase):
    def test_request_refuses_other_host(self):
        with mock.patch.object(caldav._OPENER, "open") as net:
            with self.assertRaises(auth.HttpError):
                caldav.request(TOK, "GET", "https://evil.example/calendars/x.ics")
            with self.assertRaises(auth.HttpError):
                caldav.request(dict(TOK, base="http://caldav.yandex.ru"), "GET", "/x")
            net.assert_not_called()

    def test_redirect_is_refused_not_followed(self):
        # urllib follows a GET's redirect with every header, Authorization
        # included, to wherever it points: another host, or plain http.
        import email.message
        import io
        import urllib.response
        seen = []

        def https_open(handler, req):
            seen.append(req.full_url)
            h = email.message.Message()
            h["Location"] = "https://evil.example/steal"
            resp = urllib.response.addinfourl(io.BytesIO(b""), h, req.full_url, code=302)
            resp.msg = "Found"
            return resp
        with mock.patch.object(caldav.urllib.request.HTTPSHandler, "https_open", https_open):
            with self.assertRaises(auth.HttpError) as cm:
                caldav.request(TOK, "GET", "/calendars/me%40astral.ru/events-default/x.ics")
        self.assertEqual(cm.exception.code, 302)
        self.assertEqual(seen, ["https://caldav.yandex.ru/calendars/me%40astral.ru/events-default/x.ics"])

    def test_discover_follows_principal_to_home(self):
        fake = replies(PRINCIPAL, HOME_SET)
        with mock.patch.object(caldav, "request", fake):
            self.assertEqual(caldav.discover(TOK), "/calendars/me%40astral.ru/")
        self.assertEqual([(m, p, h["Depth"]) for m, p, h in fake.calls],
                         [("PROPFIND", "", "0"), ("PROPFIND", "/principals/users/me%40astral.ru/", "0")])


class Accounts(unittest.TestCase):
    """add_caldav keeps the address attendees are matched on, which a login needn't be."""

    def add(self, *args):
        saved = []
        with mock.patch("getpass.getpass", return_value="pw"), \
                mock.patch.object(caldav, "discover", return_value="/home/"), \
                mock.patch.object(caldav, "calendars", return_value=[]), \
                mock.patch.object(auth, "secret_store"), \
                mock.patch.object(auth, "save_account", side_effect=saved.append):
            auth.add_caldav(*args)
        return saved[0]

    def test_email_defaults_to_the_login(self):
        self.assertEqual(self.add("Y", "https://caldav.yandex.ru", "me@astral.ru")["email"], "me@astral.ru")

    def test_email_can_differ_from_the_login(self):
        a = self.add("N", "https://cloud.example.org/remote.php/dav", "max", "", "max@example.org")
        self.assertEqual((a["user"], a["email"], a["base"]), ("max", "max@example.org", "https://cloud.example.org/remote.php/dav"))


class Calendars(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(caldav, "request", replies(HOME)):
            self.cals = caldav.calendars(TOK)

    def test_only_event_calendars(self):
        self.assertEqual([c["id"] for c in self.cals],
                         ["/calendars/me%40astral.ru/events-123/", "/calendars/me%40astral.ru/events-default/"])

    def test_fields(self):
        work, mine = self.cals
        self.assertEqual((work["name"], work["color"], work["editable"], work["primary"]),
                         ("Работа", "#3F51B5", False, False))
        self.assertEqual((mine["name"], mine["color"], mine["editable"], mine["primary"]),
                         ("Мои события", "", True, True))
        self.assertEqual(mine["defaultRemind"], [])


WINDOW = ("2026-08-24T00:00:00Z", "2027-01-26T00:00:00Z")


def reported(*objects):
    """A server holding these (href, etag, ics) objects: PROPFIND lists their
    ETags, REPORT returns them."""
    listing, body = etags(*[(h, e) for h, e, _ in objects]), report(*objects)

    def fake(tok, method, path, data=None, headers=None):
        fake.calls.append((method, path, data))
        return 207, {}, listing if method == "PROPFIND" else body
    fake.calls = []
    return fake


class Fetch(unittest.TestCase):
    def read(self, *objects):
        fake = reported(*objects)
        with mock.patch.object(caldav, "request", fake):
            events, removed, cursor = caldav.fetch("Y", TOK, CAL, WINDOW)
        return {e["title"]: e for e in events}, removed, cursor, fake.calls

    def test_unchanged_etags_read_no_events(self):
        cursor = self.read(("/c/single.ics", '"e1"', SINGLE))[2]
        fake = reported(("/c/single.ics", '"e1"', SINGLE))
        with mock.patch.object(caldav, "request", fake):
            self.assertEqual(caldav.fetch("Y", TOK, CAL, WINDOW, cursor), ([], [], cursor))
        self.assertEqual([c[0] for c in fake.calls], ["PROPFIND"])

    def test_an_edited_event_asks_for_a_whole_read(self):
        # Yandex's ctag doesn't move when an event is edited; its ETag does.
        cursor = self.read(("/c/single.ics", '"e1"', SINGLE))[2]
        with mock.patch.object(caldav, "request", reported(("/c/single.ics", '"e1-edited"', SINGLE))):
            with self.assertRaises(caldav.Changed):
                caldav.fetch("Y", TOK, CAL, WINDOW, cursor)

    def test_query_asks_for_expansion_of_the_window(self):
        _, _, cursor, calls = self.read()
        self.assertEqual([(m, p) for m, p, _ in calls], [("PROPFIND", CAL["id"]), ("REPORT", CAL["id"])])
        self.assertTrue(cursor)
        self.assertIn('<c:expand start="20260824T000000Z" end="20270126T000000Z"/>', calls[1][2])

    def test_invitation(self):
        ev = self.read(("/c/single.ics", '"e1"', SINGLE))[0]["Планёрка"]
        self.assertEqual((ev["start"], ev["end"], ev["allDay"]), ("2026-09-29T07:00:00Z", "2026-09-29T08:00:00Z", False))
        self.assertEqual((ev["response"], ev["organizer"], ev["editable"]), ("needsAction", False, False))
        self.assertEqual(ev["join"], {"url": "https://telemost.yandex.ru/j/12345678901234", "kind": "telemost"})
        self.assertEqual(ev["webLink"], "https://calendar.yandex.ru/event?event_id=42")
        self.assertEqual((ev["busy"], ev["remind"], ev["location"]), (False, [15, 60], "Переговорная 5"))
        self.assertEqual((ev["recurring"], ev["seriesId"], ev["etag"]), (False, None, '"e1"'))
        self.assertEqual(ev["uid"][len("Y/%s/" % CAL["id"]):], "single.ics")

    def test_description_link_wins_over_a_stale_location(self):
        # The organizer changed the link in the description only, as the web app shows it.
        moved = SINGLE.replace("LOCATION:Переговорная 5", "LOCATION:https://telemost.yandex.ru/j/111\n"
                               "DESCRIPTION:Ссылка на телемост: https://telemost.360.yandex.ru/j/222\\nДоска")
        ev = self.read(("/c/single.ics", '"e1"', moved))[0]["Планёрка"]
        self.assertEqual(ev["join"], {"url": "https://telemost.360.yandex.ru/j/222", "kind": "telemost"})
        self.assertEqual(ev["description"], "Ссылка на телемост: https://telemost.360.yandex.ru/j/222\nДоска")

    def test_occurrences_of_own_series(self):
        fake = reported(("/c/own.ics", '"e2"', EXPANDED))
        with mock.patch.object(caldav, "request", fake):
            occ = caldav.fetch("Y", TOK, CAL, WINDOW)[0]
        self.assertEqual([e["uid"].split("/")[-1] for e in occ],
                         ["own.ics#20261005T070000Z", "own.ics#20261006T070000Z"])
        self.assertTrue(all(e["recurring"] and e["seriesId"] == "own.ics" for e in occ))
        self.assertTrue(all(e["organizer"] and e["editable"] and e["response"] == "organizer" for e in occ))
        self.assertEqual(occ[0]["webLink"], "https://calendar.yandex.ru/")

    def test_all_day(self):
        ev = self.read(("/c/a.ics", '"e3"', ALLDAY))[0]["Отпуск"]
        self.assertEqual((ev["allDay"], ev["start"], ev["end"]), (True, "2026-10-10", "2026-10-12"))

    def test_unknown_tzid_event_still_listed(self):
        self.assertIn("From Outlook", self.read(("/c/o.ics", '"e4"', OUTLOOK_ZONE))[0])

    def test_series_is_expanded_around_its_exceptions(self):
        # Yandex ignores <C:expand>: the rule is expanded here, and an
        # occurrence that was moved or edited comes as its own VEVENT instead.
        fake = reported(("/c/s.ics", '"e5"', SERIES))
        with mock.patch.object(caldav, "request", fake):
            events = caldav.fetch("Y", TOK, CAL, WINDOW)[0]
        byid = {e["uid"].split("#")[-1]: e for e in events}
        self.assertEqual(len(events), 10)
        moved = byid["20261007T070000Z"]
        self.assertEqual((moved["title"], moved["start"], moved["response"]),
                         ("Standup (moved)", "2026-10-07T09:00:00Z", "accepted"))
        first = byid["20261005T070000Z"]
        self.assertEqual((first["title"], first["start"], first["end"], first["response"], first["remind"]),
                         ("Standup", "2026-10-05T07:00:00Z", "2026-10-05T07:30:00Z", "needsAction", [10]))
        self.assertTrue(all(e["recurring"] and e["seriesId"] == "s.ics" and e["etag"] == '"e5"' for e in events))
        self.assertTrue(first["uid"].startswith("Y/%s/s.ics#" % CAL["id"]))

    def test_series_outside_the_window_is_cut(self):
        long = SERIES.replace("RRULE:FREQ=DAILY;COUNT=10", "RRULE:FREQ=DAILY").replace(
            ":20261005T", ":20260801T")
        with mock.patch.object(caldav, "request", reported(("/c/s.ics", '"e5"', long))):
            events = caldav.fetch("Y", TOK, CAL, WINDOW)[0]
        starts = sorted(e["start"] for e in events)
        self.assertEqual((starts[0], starts[-1]), ("2026-08-24T07:00:00Z", "2027-01-25T07:00:00Z"))

    def test_unsupported_rule_shows_only_its_exceptions(self):
        monthly = SERIES.replace("RRULE:FREQ=DAILY;COUNT=10", "RRULE:FREQ=MONTHLY;BYMONTHDAY=5")
        with mock.patch.object(caldav, "request", reported(("/c/s.ics", '"e5"', monthly))):
            events = caldav.fetch("Y", TOK, CAL, WINDOW)[0]
        self.assertEqual([e["title"] for e in events], ["Standup (moved)"])


class Sync(unittest.TestCase):
    """A changed calendar is read whole by the sync, dropping what's gone."""

    def test_changed_calendar_replaces_its_events(self):
        # The fixture's days sit inside the sync window, which is measured from today.
        today = datetime.strptime(sync.window_now()[0], "%Y-%m-%d")
        allday = ALLDAY.replace("20261010", (today + timedelta(days=1)).strftime("%Y%m%d")) \
                       .replace("20261012", (today + timedelta(days=3)).strftime("%Y%m%d"))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(sync, "CACHE", d), \
                mock.patch.object(auth, "caldav_access", return_value=TOK), \
                mock.patch.object(auth, "hidden_calendars", return_value={}), \
                mock.patch.object(caldav, "calendars", return_value=[CAL]), \
                mock.patch.object(caldav, "request", reported(("/c/a.ics", '"e3"', allday))):
            stale = "Y/%s/gone.ics" % CAL["id"]
            sync.write_private(os.path.join(d, "state-Y.json"), {
                "windowDay": sync.window_now()[0],
                "calendars": {CAL["id"]: dict(CAL, cursor="an older version", fullAt=time.time())},
                "events": {stale: {"uid": stale, "calendar": CAL["id"], "status": "confirmed"}}})
            st = sync.sync_account({"name": "Y", "provider": "caldav"}, False, lambda *_: None)
        self.assertEqual(st["status"], "ok", st.get("error"))
        self.assertEqual([e["title"] for e in st["events"].values()], ["Отпуск"])
        self.assertNotIn(st["calendars"][CAL["id"]]["cursor"], (None, "an older version"))


HREF = "/calendars/me%40astral.ru/events-default/series.ics"
ONE = "/calendars/me%40astral.ru/events-default/single.ics"


class Writes(unittest.TestCase):
    """The one write left: this account's answer to an invitation."""

    def setUp(self):
        self.srv = FakeServer({HREF: (SERIES, '"s1"'), ONE: (SINGLE, '"e1"')})
        patcher = mock.patch.object(caldav, "request", self.srv)
        patcher.start()
        self.addCleanup(patcher.stop)

    def vevents(self, path):
        from omcal import ical
        return ical.parse(self.srv.objects[path][0]).find("VEVENT")

    def mine(self, ev):
        return [g for g in ev.all("ATTENDEE") if g.value == "mailto:me@astral.ru"][0]

    def test_respond_to_a_single_event(self):
        caldav.respond(TOK, ONE, '"e1"', None, "tentative")
        (ev,) = self.vevents(ONE)
        self.assertEqual(self.mine(ev).params, {"PARTSTAT": "TENTATIVE"})
        self.assertEqual(ev.get("X-TELEMOST-CONFERENCE").value, "https://telemost.yandex.ru/j/12345678901234")
        self.assertEqual(self.srv.puts()[0][2]["If-Match"], '"e1"')

    def test_put_without_etag_reads_the_new_one(self):
        self.srv.etag_on_put = False
        etag = caldav.respond(TOK, ONE, '"e1"', None, "accept")
        self.assertEqual(etag, self.srv.objects[ONE][1])
        caldav.respond(TOK, ONE, etag, None, "decline")   # the next answer isn't a conflict

    def test_stale_local_copy_is_a_conflict(self):
        with self.assertRaises(auth.Conflict):
            caldav.respond(TOK, ONE, '"old"', None, "accept")
        self.assertEqual(self.srv.puts(), [])

    def test_respond_for_one_occurrence(self):
        caldav.respond(TOK, HREF, '"s1"', "20261006T070000Z", "accept")
        evs = self.vevents(HREF)
        self.assertEqual(len(evs), 3)
        new = evs[-1]
        self.assertEqual((new.get("RECURRENCE-ID").value, new.get("RECURRENCE-ID").params),
                         ("20261006T100000", {"TZID": "Europe/Moscow"}))
        self.assertIsNone(new.get("RRULE"))
        self.assertEqual(self.mine(new).params, {"PARTSTAT": "ACCEPTED"})
        self.assertEqual(evs[0].all("ATTENDEE")[0].params["PARTSTAT"], "NEEDS-ACTION")

    def test_respond_for_the_series(self):
        caldav.respond(TOK, HREF, '"s1"', "20261006T070000Z", "decline", series=True)
        self.assertEqual([e.all("ATTENDEE")[0].params["PARTSTAT"] for e in self.vevents(HREF)],
                         ["DECLINED", "DECLINED"])

    def test_respond_when_not_on_the_guest_list(self):
        with self.assertRaises(caldav.NotInvited):
            caldav.respond(dict(TOK, email="someone@else.ru"), ONE, '"e1"', None, "accept")
        self.assertEqual(self.srv.puts(), [])

    def test_504_that_landed_is_not_resent(self):
        self.srv.after[("PUT", ONE)] = 504
        etag = caldav.respond(TOK, ONE, '"e1"', None, "accept")
        self.assertEqual(len(self.srv.puts()), 1)
        self.assertEqual(etag, self.srv.objects[ONE][1])

    def test_504_that_did_not_land_is_sent_once_more(self):
        self.srv.fail[("PUT", ONE)] = 504
        caldav.respond(TOK, ONE, '"e1"', None, "accept")
        self.assertEqual(len(self.srv.puts()), 2)
        self.assertEqual(self.mine(self.vevents(ONE)[0]).params, {"PARTSTAT": "ACCEPTED"})


class Edits(unittest.TestCase):
    """edit.respond finds the object and occurrence from the uid, calls the provider, patches the local copy."""

    def setUp(self):
        from omcal import edit
        self.edit = edit
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        acc = {"name": "Y", "provider": "caldav", "email": TOK["email"]}
        self.uid = "Y/%s/series.ics#20261006T070000Z" % CAL["id"]
        self.other = "Y/%s/series.ics#20261007T070000Z" % CAL["id"]
        ev = lambda uid: {"uid": uid, "account": "Y", "calendar": CAL["id"], "title": "Standup", "allDay": False,
                          "start": "2026-10-06T07:00:00Z", "end": "2026-10-06T07:30:00Z", "status": "confirmed",
                          "organizer": False, "response": "needsAction", "recurring": True,
                          "seriesId": "series.ics", "editable": True, "etag": '"s1"', "location": "", "busy": True}
        for p in (mock.patch.object(sync, "CACHE", self.dir.name),
                  mock.patch.object(auth, "load_accounts", return_value=[acc]),
                  mock.patch.object(auth, "caldav_access", return_value=TOK)):
            p.start()
            self.addCleanup(p.stop)
        sync.write_private(os.path.join(self.dir.name, "state-Y.json"), {
            "calendars": {CAL["id"]: CAL}, "events": {self.uid: ev(self.uid), self.other: ev(self.other)}})

    def state(self):
        return sync.read_json(os.path.join(self.dir.name, "state-Y.json"), {})["events"]

    def test_answer_stamps_the_new_etag_on_every_occurrence(self):
        with mock.patch.object(caldav, "respond", return_value='"s2"'):
            self.edit.respond(self.other, "accept")
        self.assertEqual({e["etag"] for e in self.state().values()}, {'"s2"'})

    def test_respond(self):
        with mock.patch.object(caldav, "respond", return_value='"s2"') as r:
            self.edit.respond(self.uid, "decline")
        r.assert_called_once_with(TOK, CAL["id"] + "series.ics", '"s1"', "20261006T070000Z", "decline", False)
        self.assertEqual(self.state()[self.uid]["response"], "declined")
        self.assertEqual(self.state()[self.other]["response"], "needsAction")

    def test_respond_for_the_series_marks_every_occurrence(self):
        with mock.patch.object(caldav, "respond", return_value='"s2"'):
            self.edit.respond(self.uid, "accept", series=True)
        self.assertEqual({e["response"] for e in self.state().values()}, {"accepted"})


if __name__ == "__main__":
    unittest.main()
