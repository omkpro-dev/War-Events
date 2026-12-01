"""Final fix wave for Science and Tech: section-salted ids, tech exclusions, events kept until they end."""
import hashlib, os, sys, unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # news-feed
sys.path.insert(0, HERE)

import fetch_economy as e  # noqa: E402
import fetch_science as s  # noqa: E402
import fetch_tech as t  # noqa: E402


def iso(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def arts(now):
    """The same three articles, as each section's build_story reads them."""
    return [{"key": "reuters.com/same-article-%d" % i, "url": "https://%s/a" % d,
             "title": "Nvidia unveils new AI chip for data centres", "outlet": o, "time": iso(now - timedelta(minutes=i)),
             "place": "", "placeFrom": "", "topics": {"chips": 2}, "desc": ""}
            for i, (o, d) in enumerate([("Reuters", "reuters.com"), ("AP", "apnews.com"), ("Bloomberg", "bloomberg.com")])]


class SectionSaltedIds(unittest.TestCase):
    def test_same_article_gives_different_ids_per_section(self):
        now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        first = arts(now)[-1]["key"]   # build_story names a story after its oldest article
        economy_id = "auto-" + hashlib.sha1(first.encode()).hexdigest()[:12]
        sci = s.build_story({"arts": [dict(a) for a in arts(now)]}, now)["id"]
        tech = t.build_story({"arts": [dict(a) for a in arts(now)]}, now)["id"]
        eco = e.build_story({"arts": [dict(a) for a in arts(now)]}, now)["id"]
        self.assertEqual(eco, economy_id)          # Economy's ids are unchanged
        self.assertTrue(sci.startswith("auto-") and tech.startswith("auto-"))   # remove.txt matches "auto-"
        self.assertEqual(len({sci, tech, eco}), 3)
        self.assertEqual(sci, "auto-" + hashlib.sha1(("science:" + first).encode()).hexdigest()[:12])
        self.assertEqual(tech, "auto-" + hashlib.sha1(("tech:" + first).encode()).hexdigest()[:12])

    def test_science_study_id_is_salted(self):
        now = s.now_utc()
        q = s.qualify_study({"title": "Gene therapy restores hearing in children with inherited deafness",
                             "url": "https://www.thelancet.com/x", "outlet": "The Lancet", "time": now - timedelta(days=1)}, now)
        sid = s.build_study(q, now)["id"]
        self.assertTrue(sid.startswith("study-"))
        self.assertEqual(sid, "study-" + hashlib.sha1(("science:" + q["key"]).encode()).hexdigest()[:12])
        self.assertNotEqual(sid, "study-" + hashlib.sha1(q["key"].encode()).hexdigest()[:12])

    def test_carry_ids_keeps_previous_id_with_salted_scheme(self):
        now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        old = t.build_story({"arts": [dict(a) for a in arts(now)]}, now)
        # The next run: the oldest article aged out, so the fresh id differs, but the story shares coverage.
        later = [dict(a) for a in arts(now)][:2]
        new = t.build_story({"arts": later}, now)
        self.assertNotEqual(new["id"], old["id"])
        t.carry_ids([new], [old])
        self.assertEqual(new["id"], old["id"])


class TechExclusions(unittest.TestCase):
    def test_gaming_business_news_is_kept(self):
        self.assertTrue(t.is_tech("Microsoft cuts 1,000 jobs in gaming unit", ""))
        self.assertTrue(t.is_tech("Tencent buys video game studio in $3bn deal", ""))
        self.assertTrue(t.is_tech("Apple gadget sales slow in China", ""))
        self.assertTrue(t.is_tech("Apple pulls app from App Store after court order", ""))


class TechEventsUntilTheyEnd(unittest.TestCase):
    NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

    def test_running_event_is_kept_with_its_start_time(self):
        ev = [{"name": "Expo", "time": iso(self.NOW - timedelta(days=1)), "end": iso(self.NOW + timedelta(days=1)),
               "place": "Berlin", "url": "https://example.com/"}]
        got = t.load_events_list(ev, self.NOW)
        self.assertEqual([i["name"] for i in got], ["Expo"])
        self.assertEqual(got[0]["time"], iso(self.NOW - timedelta(days=1)))   # the app shows the start date
        self.assertEqual(got[0]["end"], iso(self.NOW + timedelta(days=1)))
        self.assertEqual([i["name"] for i in t.upcoming(got, [], self.NOW)], ["Expo"])

    def test_event_dropped_after_its_end_and_no_end_falls_back_to_time(self):
        ev = [{"name": "Over", "time": iso(self.NOW - timedelta(days=3)), "end": iso(self.NOW - timedelta(hours=1))},
              {"name": "Started", "time": iso(self.NOW - timedelta(hours=1))},
              {"name": "Bad end", "time": iso(self.NOW + timedelta(days=1)), "end": "soon"},
              {"name": "Ahead", "time": iso(self.NOW + timedelta(days=2))}]
        got = t.load_events_list(ev, self.NOW)
        self.assertEqual([i["name"] for i in got], ["Bad end", "Ahead"])
        self.assertNotIn("end", got[1])
        self.assertEqual(t.upcoming(got, [], self.NOW), got)

    def test_seeded_events_end_on_their_last_day(self):
        import json
        with open(os.path.join(HERE, "tech_events.json"), encoding="utf-8") as f:
            ev = {x["name"]: x for x in json.load(f)}
        self.assertEqual(ev["CES 2027"]["end"], "2027-01-09T23:59:59Z")
        self.assertEqual(ev["IFA 2027"]["end"], "2027-09-07T23:59:59Z")
        for x in ev.values():
            self.assertTrue(x["end"] > x["time"], x["name"])
        ces = t.load_events_list(list(ev.values()), datetime(2027, 1, 8, 9, tzinfo=timezone.utc))
        self.assertEqual(ces[0]["name"], "CES 2027")


if __name__ == "__main__":
    unittest.main()
