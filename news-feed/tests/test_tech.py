import io, json, os, sys, tempfile, unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # news-feed
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)

import fetch_tech as t  # noqa: E402

FIXED_NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def iso(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rb(p):
    with open(p, "rb") as f:
        return f.read()


def jl(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def put(p, data):
    with open(p, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)


def quiet():
    return mock.patch.object(t, "log", lambda *a: None)


class TechNewsTests(unittest.TestCase):
    def test_tech_paths_are_its_own(self):
        import fetch_economy as e, fetch_news as w
        self.assertEqual(os.path.basename(t.OUTPUT), "tech_developments.json")
        self.assertEqual(os.path.basename(t.UPCOMING), "tech_upcoming.json")
        for other in (e, w):
            self.assertNotEqual(t.STORE, other.STORE)
            self.assertNotEqual(os.path.basename(t.OUTPUT), os.path.basename(other.OUTPUT))
        self.assertFalse(hasattr(t, "STUDY_STORE"))
        self.assertFalse(hasattr(t, "collect_studies"))
        wf = rb(os.path.join(ROOT, ".github/workflows/update-tech.yml")).decode()
        for must in ("tech-data", "SECTION: tech", "  push:\n    branches: [main]", '*/20 * * * *', "tech_upcoming.json",
                     "timeout-minutes: 12", 'ENRICH_MAX: "12"', 'ENRICH_BUDGET_S: "240"',
                     '{"git":{"deploymentEnabled":false}}', "news-feed/tech_seen.json",
                     "news-feed/tech_relevance.json", "news-feed/tech_enrich_cache.json", "fetch_tech.py"):
            self.assertIn(must, wf)
        for never in ("economy", "science", "news-data", "NEWSAPI_KEY", "GNEWS_KEY", "key_developments.json", "studies",
                      "study_check"):
            self.assertNotIn(never, wf)

    def test_upcoming_file_is_restored_and_published(self):
        wf = rb(os.path.join(ROOT, ".github/workflows/update-tech.yml")).decode()
        restore = wf.split("Previous data", 1)[1].split("Fetch stories", 1)[0]
        publish = wf.split("Publish to tech-data", 1)[1]
        self.assertIn("tech_upcoming.json", restore)
        self.assertIn("tech_upcoming.json", publish)
        # the hand-kept events list comes from the checkout (main), never from the data branch
        self.assertNotIn("tech_events.json", restore)

    def test_is_tech(self):
        self.assertTrue(t.is_tech("Nvidia unveils new AI chip", ""))
        self.assertFalse(t.is_tech("Wheat prices jump after drought", ""))
        self.assertTrue(t.is_tech("Hackers breach telecom networks in major cyberattack", ""))
        self.assertTrue(t.is_tech("Apple's new iPhone sales beat forecasts", ""))
        self.assertFalse(t.is_tech("Best AI phones to buy this Black Friday: deals of the day", ""))
        self.assertFalse(t.is_tech("Striker scores twice in cup final", ""))

    def test_relevance_call_is_cheap_and_about_tech(self):
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):   # never touches the network
            sent.append(json.loads(req.data))
            return Reply(json.dumps({"model": t.MODEL, "content": [{"type": "text", "text": "[0]"}]}).encode())

        arts = [{"title": "Nvidia unveils new AI chip", "outlet": "Reuters"}]
        with mock.patch.object(t, "ANTHROPIC_KEY", "test-key"), \
                mock.patch.object(t.urllib.request, "urlopen", fake_urlopen), quiet():
            kept = t.ai_relevant(arts, {})
        self.assertEqual(kept, arts)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["thinking"], {"type": "disabled"})
        self.assertEqual(sent[0]["output_config"], {"effort": "low"})
        prompt = sent[0]["messages"][0]["content"]
        self.assertIn("technology", prompt)
        self.assertNotIn("economy", prompt.lower())

    def test_no_paid_news_keys_in_code(self):
        self.assertFalse(hasattr(t, "NEWSAPI_KEY"))
        self.assertFalse(hasattr(t, "GNEWS_KEY"))

    def test_placeless_article_is_kept(self):
        a = {"title": "OpenAI releases a new AI model for coding", "url": "https://x.com/1",
             "outlet": "Reuters", "time": t.now_utc(), "desc": ""}
        q = t.qualify(a, t.now_utc())
        self.assertIsNotNone(q); self.assertEqual(q["place"], "")

    def test_keep_applies_tech_rule(self):
        base = {"score": 10, "headline": "Nvidia unveils chip", "body": ""}
        two = dict(base, id="a", outlets=["The Verge", "Engadget"])
        no_tier1 = dict(base, id="b", outlets=["Engadget", "Gizmodo", "9to5Mac"])
        good = dict(base, id="c", outlets=["The Verge", "Engadget", "Gizmodo"])
        state = dict(base, id="d", outlets=["Reuters", "Xinhua", "China Daily"])   # one state's media counts once
        self.assertEqual([s["id"] for s in t.keep([two, no_tier1, good, state], [])], ["c"])

    def test_tech_tier1_outlets_rank_and_are_not_capped(self):
        for name in ("The Verge", "Wired", "Ars Technica", "TechCrunch"):
            self.assertEqual(t.tier(name), 1, name)
        stories = [{"outlets": ["TechCrunch"]} for _ in range(5)] + [{"outlets": ["Gizmodo"]} for _ in range(5)]
        capped = t.apply_caps(stories)
        self.assertEqual(sum(1 for s in capped if s["outlets"][0] == "TechCrunch"), 5)
        self.assertEqual(sum(1 for s in capped if s["outlets"][0] == "Gizmodo"), 2)

    def test_every_tier1_name_is_produced_by_a_feed(self):
        produced = {n for n, _ in t.RSS_FEEDS} | set(t.OUTLETS.values())
        self.assertEqual(t.ranking.TECH_TIER1 - produced, set())

    def test_story_gets_a_topic_guess(self):
        now = t.now_utc()
        arts = [{"key": f"k{i}", "url": f"https://{d}/a", "title": "Nvidia unveils new AI chip for data centres",
                 "outlet": o, "time": iso(now), "place": "", "placeFrom": "", "topics": {"chips": 2}}
                for i, (o, d) in enumerate([("Reuters", "reuters.com"), ("The Verge", "theverge.com"),
                                            ("Engadget", "engadget.com")])]
        s = t.build_story({"arts": arts}, now)
        self.assertIn(s["topic"], t.topics.TECH_TOPICS)
        self.assertEqual(s["topic"], t.topics.guess_topic("tech", arts[0]["title"]))
        self.assertNotEqual(s["topic"], "Other")

    def test_no_indian_or_pakistani_outlets(self):
        now = t.now_utc()
        for outlet, url in [("Mint", "https://www.livemint.com/x"), ("Someone", "https://www.example.in/x"),
                            ("Dawn", "https://www.dawn.com/x")]:
            a = {"title": "Nvidia unveils new AI chip for data centres", "url": url, "outlet": outlet, "time": now}
            self.assertIsNone(t.qualify(a, now), outlet + " " + url)


class TechUpcomingTests(unittest.TestCase):
    def test_tech_companies(self):
        self.assertEqual(t.TECH_COMPANIES, ["Apple", "Microsoft", "Alphabet", "Amazon", "Meta", "Nvidia", "TSMC",
                                            "Samsung", "Intel", "AMD", "Tesla", "Netflix"])

    def test_events_file_valid_and_past_dropped(self):
        ev = jl(os.path.join(HERE, "tech_events.json"))
        self.assertTrue(ev)
        self.assertTrue(all({"name", "time"} <= set(e) for e in ev))
        self.assertTrue(all(set(e) <= {"name", "time", "end", "place", "url"} for e in ev))
        self.assertTrue(all(e["url"].startswith("https://") for e in ev if e.get("url")))
        # every seeded event was confirmed and is still ahead on the day it was written
        self.assertEqual(len(t.load_events_list(ev, FIXED_NOW)), len(ev))
        self.assertEqual(t.load_events_list([{"name": "Old", "time": "2020-01-01T00:00:00Z"}], FIXED_NOW), [])

    def test_load_events_list_skips_malformed(self):
        items = [{"name": "CES", "time": "2027-01-06T12:00:00Z", "place": "Las Vegas", "url": "https://www.ces.tech/"},
                 {"name": "", "time": "2027-01-07T12:00:00Z"}, {"name": "No time"}, {"name": "Bad", "time": "soon"},
                 "not a dict", {"name": "Bad url", "time": "2027-02-01T12:00:00Z", "url": "javascript:alert(1)"},
                 {"name": 5, "time": "2027-02-01T12:00:00Z"}]
        got = t.load_events_list(items, FIXED_NOW)
        self.assertEqual(got[0], {"kind": "event", "name": "CES", "time": "2027-01-06T12:00:00Z",
                                  "place": "Las Vegas", "url": "https://www.ces.tech/"})
        self.assertEqual(got[1], {"kind": "event", "name": "Bad url", "time": "2027-02-01T12:00:00Z", "place": "", "url": ""})
        self.assertEqual(len(got), 2)
        self.assertEqual(t.load_events_list({"not": "a list"}, FIXED_NOW), [])

    def test_load_events_none_when_unreadable(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(t.load_events(os.path.join(d, "missing.json"), FIXED_NOW))
            bad = os.path.join(d, "bad.json")
            put(bad, "<html>oops</html>")
            self.assertIsNone(t.load_events(bad, FIXED_NOW))
            obj = os.path.join(d, "obj.json")
            put(obj, '{"name": "x"}')
            self.assertIsNone(t.load_events(obj, FIXED_NOW))
            good = os.path.join(d, "good.json")
            put(good, '[{"name": "CES", "time": "2027-01-06T12:00:00Z"}]')
            self.assertEqual([e["name"] for e in t.load_events(good, FIXED_NOW)], ["CES"])

    def test_parse_earnings(self):
        # no reliable free keyless earnings source exists: a readable reply gives no items, a broken one gives None
        self.assertEqual(t.parse_earnings(b'{"data": []}', FIXED_NOW), [])
        self.assertIsNone(t.parse_earnings(b"<html>Access denied</html>", FIXED_NOW))
        self.assertIsNone(t.parse_earnings(b"", FIXED_NOW))
        self.assertIsNone(t.parse_earnings(None, FIXED_NOW))
        self.assertEqual(t.EARNINGS_URL, "")

    def test_upcoming_merges_and_sorts(self):
        events = [{"kind": "event", "name": "MWC", "time": "2027-03-01T12:00:00Z", "place": "Barcelona", "url": ""},
                  {"kind": "event", "name": "CES", "time": "2027-01-06T12:00:00Z", "place": "Las Vegas", "url": ""},
                  {"kind": "event", "name": "Gone", "time": "2026-11-30T12:00:00Z", "place": "", "url": ""}]
        earnings = [{"kind": "earnings", "name": "Apple earnings", "time": "2027-01-28T21:00:00Z", "place": "", "url": ""},
                    {"kind": "earnings", "name": "Apple earnings", "time": "2027-01-28T21:00:00Z", "place": "", "url": ""}]
        got = t.upcoming(events, earnings, FIXED_NOW)
        self.assertEqual([i["name"] for i in got], ["CES", "Apple earnings", "MWC"])
        many = [{"kind": "event", "name": f"E{n}", "time": f"2027-01-{n + 10:02d}T12:00:00Z", "place": "", "url": ""}
                for n in range(12)]
        got = t.upcoming(many, [], FIXED_NOW)
        self.assertEqual(len(got), 8)
        self.assertEqual(got[0]["name"], "E0")
        self.assertEqual(t.upcoming([], [], FIXED_NOW), [])

    def test_write_upcoming_shape_and_stable_when_unchanged(self):
        items = [{"kind": "event", "name": "CES", "time": "2027-01-06T12:00:00Z", "place": "Las Vegas", "url": ""}]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tech_upcoming.json")
            self.assertTrue(t.write_upcoming(items, p, FIXED_NOW))
            data = jl(p)
            self.assertEqual(data, {"updated": iso(FIXED_NOW), "items": items})
            before = rb(p)
            later = datetime(2026, 12, 1, 13, 0, 0, tzinfo=timezone.utc)
            self.assertFalse(t.write_upcoming(items, p, later))   # same items: no new "updated", no new commit
            self.assertEqual(rb(p), before)
            self.assertFalse(t.write_upcoming(None, p, later))
            self.assertEqual(rb(p), before)

    def test_tech_upcoming_kept_when_sources_fail(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tech_upcoming.json")
            original = b'{"updated": "2026-11-30T00:00:00Z", "items": [{"kind": "event", "name": "CES"}]}\n'
            put(p, original)
            good_events = os.path.join(d, "events.json")
            put(good_events, '[{"name": "MWC", "time": "2027-03-01T12:00:00Z"}]')
            missing = os.path.join(d, "missing.json")

            def fetch(url):   # never touches the network
                return b"<html>Service unavailable</html>"

            with quiet(), mock.patch.object(t, "EARNINGS_URL", "https://earnings.invalid/x"), \
                    mock.patch.object(t, "parse_earnings", lambda data, now: None):
                # both sources fail
                self.assertFalse(t.update_upcoming(FIXED_NOW, path=p, events_path=missing, fetch=fetch))
                self.assertEqual(rb(p), original)
                # earnings fail, events fine
                self.assertFalse(t.update_upcoming(FIXED_NOW, path=p, events_path=good_events, fetch=fetch))
                self.assertEqual(rb(p), original)

            def boom(url):
                raise OSError("timed out")

            with quiet(), mock.patch.object(t, "EARNINGS_URL", "https://earnings.invalid/x"):
                self.assertFalse(t.update_upcoming(FIXED_NOW, path=p, events_path=good_events, fetch=boom))
                self.assertEqual(rb(p), original)
            with quiet():
                # events file unreadable, no earnings source configured
                self.assertFalse(t.update_upcoming(FIXED_NOW, path=p, events_path=missing, fetch=boom))
                self.assertEqual(rb(p), original)
                # both fine: the file is rewritten from the events list
                self.assertTrue(t.update_upcoming(FIXED_NOW, path=p, events_path=good_events, fetch=boom))
                self.assertEqual([i["name"] for i in jl(p)["items"]], ["MWC"])


if __name__ == "__main__":
    unittest.main()
