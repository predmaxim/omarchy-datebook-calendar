"""calendar-ctl busy: the busy intervals for a window, from synthetic events.

    python3 -B -m unittest discover -s tests -p '*_test.py'
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "..", "scripts", "calendar-ctl")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
from omcal import files  # noqa: E402
from omcal.busy import busy  # noqa: E402
from omcal.model import parse_instant  # noqa: E402


def ev(start, end, **kw):
    e = {"uid": "a/c/" + start, "account": "a", "calendar": "c", "title": "x", "allDay": False,
         "start": start, "end": end, "response": "accepted", "status": "confirmed", "busy": True}
    e.update(kw)
    return e


def run(events, frm="2026-12-05T00:00:00Z", to="2026-12-06T00:00:00Z"):
    return [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in
            busy(events, parse_instant(frm), parse_instant(to))]


class Busy(unittest.TestCase):
    def test_skips_free_declined_allday_cancelled(self):
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z", busy=False),
                  ev("2026-12-05T12:00:00Z", "2026-12-05T13:00:00Z", response="declined"),
                  ev("2026-12-05", "2026-12-06", allDay=True),
                  ev("2026-12-05T14:00:00Z", "2026-12-05T15:00:00Z", status="cancelled"),
                  ev("2026-12-05T16:00:00Z", "2026-12-05T17:00:00Z", response="tentative")]
        self.assertEqual(run(events), [("16:00", "17:00")])

    def test_merges_overlaps_and_clips(self):
        events = [ev("2026-12-05T10:30:00Z", "2026-12-05T12:00:00Z"),
                  ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z"),
                  ev("2026-12-04T23:00:00Z", "2026-12-05T01:00:00Z"),
                  ev("2026-12-05T23:00:00Z", "2026-12-06T02:00:00Z")]
        self.assertEqual(run(events), [("00:00", "01:00"), ("10:00", "12:00"), ("23:00", "00:00")])

    def test_touching_events_merge(self):
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z"),
                  ev("2026-12-05T11:00:00Z", "2026-12-05T12:00:00Z")]
        self.assertEqual(run(events), [("10:00", "12:00")])

    def test_outside_empty_and_inverted_windows(self):
        events = [ev("2026-12-07T10:00:00Z", "2026-12-07T11:00:00Z")]
        self.assertEqual(run(events), [])
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z")]
        self.assertEqual(run(events, to="2026-12-05T00:00:00Z"), [])
        self.assertEqual(run(events, frm="2026-12-06T00:00:00Z", to="2026-12-05T00:00:00Z"), [])

    def test_only_an_explicit_false_is_free(self):
        missing = ev("2026-12-05T12:00:00Z", "2026-12-05T13:00:00Z")
        del missing["busy"]
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z", busy=None), missing,
                  ev("2026-12-05T14:00:00Z", "2026-12-05T15:00:00Z", busy=False)]
        self.assertEqual(run(events), [("10:00", "11:00"), ("12:00", "13:00")])

    def test_naive_datetimes_are_refused(self):
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z")]
        aware = parse_instant("2026-12-06T00:00:00Z")
        naive = aware.replace(tzinfo=None)
        for evs in (events, []):
            for frm, to in ((naive, aware), (parse_instant("2026-12-05T00:00:00Z"), naive)):
                with self.assertRaises(ValueError):
                    busy(evs, frm, to)

    def test_odd_events_are_skipped_not_fatal(self):
        events = [None, "x", {}, {"start": "2026-12-05T10:00:00Z"},
                  ev("garbage", "2026-12-05T11:00:00Z"),
                  ev("2026-12-05T10:00:00Z", "2026-12-05T10:00:00Z"),
                  ev("2026-12-05T11:00:00Z", "2026-12-05T10:00:00Z"),
                  {"start": "2026-12-05T08:00:00Z", "end": "2026-12-05T09:00:00Z"}]
        self.assertEqual(run(events), [("08:00", "09:00")])

    def test_zone_offsets(self):
        events = [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z")]
        self.assertEqual(run(events, frm="2026-12-05T13:00:00+03:00", to="2026-12-05T15:00:00+03:00"),
                         [("10:00", "11:00")])


class Cli(unittest.TestCase):
    def ctl(self, cache_events, *args):
        with tempfile.TemporaryDirectory() as home:
            if cache_events is not None:
                d = os.path.join(home, "predmaxim.datebook")
                os.makedirs(d)
                with open(os.path.join(d, "events.json"), "wb") as f:
                    f.write(cache_events if isinstance(cache_events, bytes) else json.dumps(cache_events).encode())
            return subprocess.run([sys.executable, "-B", CTL, "busy", *args], text=True,
                                  capture_output=True, env=dict(os.environ, XDG_CACHE_HOME=home))

    def test_cli_prints_json(self):
        p = self.ctl({"generatedAt": "2026-12-05T08:00:00Z",
                      "events": [ev("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z"),
                                 ev("2026-12-05T10:30:00Z", "2026-12-05T12:00:00Z")]},
                     "2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {"generatedAt": "2026-12-05T08:00:00Z", "busy": [
            {"start": "2026-12-05T10:00:00Z", "end": "2026-12-05T12:00:00Z"}]})

    def test_cli_no_events_file(self):
        p = self.ctl(None, "2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z")
        self.assertEqual((p.returncode, p.stdout), (3, ""))
        self.assertIn("no events yet: run calendar-ctl sync first", p.stderr)

    def test_cli_empty_or_inverted_window(self):
        for args in (("2026-12-05T00:00:00Z", "2026-12-05T00:00:00Z"),
                     ("2026-12-06T00:00:00Z", "2026-12-05T00:00:00Z"),
                     ("2026-12-05T03:00:00+03:00", "2026-12-05T00:00:00Z")):
            p = self.ctl({"events": []}, *args)
            self.assertEqual((p.returncode, p.stdout), (1, ""), args)
            self.assertIn("calendar-ctl: ", p.stderr)
            self.assertNotIn("Traceback", p.stderr)

    def test_cli_bad_arguments(self):
        for args in (("tomorrow", "2026-12-06T00:00:00Z"), ("2026-12-05T00:00:00Z", "2026-12-06"),
                     ("2026-12-05T00:00:00", "2026-12-06T00:00:00Z")):
            p = self.ctl({"events": []}, *args)
            self.assertEqual((p.returncode, p.stdout), (1, ""), args)
            self.assertIn("calendar-ctl: ", p.stderr)
            self.assertNotIn("Traceback", p.stderr)

    def test_cli_corrupt_cache_is_no_events_yet(self):
        for bad in ([], "x", {}, {"generatedAt": "2026-12-05T08:00:00Z"}, {"events": "x"}, {"events": None},
                    b"not json{"):
            p = self.ctl(bad, "2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z")
            self.assertEqual((p.returncode, p.stdout), (3, ""), bad)
            self.assertIn("no events yet: run calendar-ctl sync first", p.stderr, bad)
            self.assertNotIn("Traceback", p.stderr, bad)

    def test_cli_empty_events_list_is_free_time(self):
        p = self.ctl({"events": []}, "2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z")
        self.assertEqual((p.returncode, json.loads(p.stdout)["busy"]), (0, []), p.stderr)

    def unsafe(self, make):
        """The CLI's answer when events.json is made unsafe or unreadable by make(path)."""
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, "predmaxim.datebook"))
            make(os.path.join(home, "predmaxim.datebook", "events.json"), home)
            return subprocess.run([sys.executable, "-B", CTL, "busy", "2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z"],
                                  text=True, capture_output=True, env=dict(os.environ, XDG_CACHE_HOME=home))

    def assertShortFailure(self, p):
        self.assertEqual((p.returncode, p.stdout), (1, ""), p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)
        self.assertTrue(p.stderr.startswith("calendar-ctl: "), p.stderr)

    def test_cli_symlinked_events_file(self):
        def make(path, home):
            target = os.path.join(home, "target.json")
            with open(target, "w") as f:
                f.write('{"events": []}')
            os.symlink(target, path)
        p = self.unsafe(make)
        self.assertShortFailure(p)
        self.assertIn("is a symlink", p.stderr)

    def test_cli_oversized_events_file(self):
        def make(path, home):
            with open(path, "wb") as f:
                f.truncate(files.MAX_FILE + 1)
        p = self.unsafe(make)
        self.assertShortFailure(p)
        self.assertIn("is larger than", p.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_cli_unreadable_events_file(self):
        def make(path, home):
            with open(path, "w") as f:
                f.write('{"events": []}')
            os.chmod(path, 0)
        self.assertShortFailure(self.unsafe(make))
