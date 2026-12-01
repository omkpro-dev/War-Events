"""Science section: fetch_science.py (a copy of fetch_economy.py), its studies, the launch list and the workflow.
Every test is offline: no network, no Claude."""
import io, json, os, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # news-feed
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)

import fetch_science as s  # noqa: E402
import outlets  # noqa: E402
import topics  # noqa: E402

FIXED_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def fixture(name):
    return os.path.join(HERE, "tests", "fixtures", name)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


class SciencePathsAndWorkflow(unittest.TestCase):
    def test_science_paths_are_its_own(self):
        import fetch_economy as e, fetch_news as w
        self.assertEqual(os.path.basename(s.OUTPUT), "science_developments.json")
        self.assertEqual(os.path.basename(s.UPCOMING), "science_upcoming.json")
        for path in (s.STORE, s.RELEVANCE, s.STUDY_STORE, s.STUDY_CHECK):
            self.assertIn("science_", os.path.basename(path))
            self.assertNotIn(path, (e.STORE, e.RELEVANCE, e.STUDY_STORE, e.STUDY_CHECK, w.STORE))
        wf = read_text(os.path.join(ROOT, ".github/workflows/update-science.yml"))
        for must in ("science-data", "SECTION: science", "  push:\n    branches: [main]", '*/20 * * * *',
                     "science_upcoming.json", "timeout-minutes: 12", 'ENRICH_MAX: "12"', 'ENRICH_BUDGET_S: "240"',
                     "news-feed/fetch_science.py", "news-feed/science_enrich_cache.json",
                     '{"git":{"deploymentEnabled":false}}'):
            self.assertIn(must, wf)
        for never in ("economy-data", "economy_", "NEWSAPI_KEY", "GNEWS_KEY", "key_developments.json", "news-data"):
            self.assertNotIn(never, wf)

    def test_upcoming_file_restored_and_published(self):
        # "keep the last good file" only works across runs if the file is restored at the start and published
        wf = read_text(os.path.join(ROOT, ".github/workflows/update-science.yml"))
        restore, publish = wf.split("Fetch stories")[0], wf.split("Publish to science-data")[1]
        for f in ("science_developments.json", "science_upcoming.json", "news-feed/science_seen.json",
                  "news-feed/science_relevance.json", "news-feed/science_enrich_cache.json",
                  "news-feed/science_studies.json", "news-feed/science_study_check.json"):
            self.assertIn(f, restore)
            self.assertIn(f, publish)


class ScienceFilter(unittest.TestCase):
    def test_is_science(self):
        self.assertTrue(s.is_science("Astronomers find water on distant exoplanet", ""))
        self.assertTrue(s.is_science("Fossil of new dinosaur species found in Argentina", ""))
        self.assertTrue(s.is_science("Webb telescope spots a comet leaving the solar system", ""))
        self.assertFalse(s.is_science("Stocks fall as Fed holds rates", ""))
        self.assertFalse(s.is_science("Striker scores twice in cup final", ""))
        self.assertFalse(s.is_science("Best telescope deals of the day for stargazers", ""))

    def test_keep_applies_science_rule(self):
        two = {"id": "a", "score": 10, "outlets": ["Nature", "Reuters"], "headline": "Comet found", "body": ""}
        no_top = dict(two, id="b", outlets=["Phys.org", "ScienceAlert", "Space.com"])
        good = dict(two, id="c", outlets=["Nature", "Phys.org", "ScienceAlert"])
        self.assertEqual([x["id"] for x in s.keep([two, no_top, good], [])], ["c"])

    def test_every_science_tier1_name_comes_from_a_feed(self):
        made = {n for n, _ in s.RSS_FEEDS} | set(s.OUTLETS.values())
        self.assertEqual(outlets.SCIENCE_TIER1 - made, set())

    def test_science_tier1_outlets_count_as_top_tier(self):
        self.assertEqual(s.tier("Nature"), 1)
        self.assertEqual(s.tier("Quanta"), 1)
        self.assertEqual(s.tier("Reuters"), 1)
        self.assertEqual(s.tier("Phys.org"), 3)
        # a top science outlet is never capped at 2 stories like an unknown outlet
        stories = [{"outlets": ["Nature"]} for _ in range(5)] + [{"outlets": ["Phys.org"]} for _ in range(5)]
        capped = s.apply_caps(stories)
        self.assertEqual(sum(1 for x in capped if x["outlets"][0] == "Nature"), 5)
        self.assertEqual(sum(1 for x in capped if x["outlets"][0] == "Phys.org"), 2)

    def test_placeless_article_is_kept(self):
        a = {"title": "Astronomers detect water vapour on a distant exoplanet", "url": "https://x.com/1",
             "outlet": "Nature", "time": s.now_utc(), "desc": ""}
        q = s.qualify(a, s.now_utc())
        self.assertIsNotNone(q)
        self.assertEqual(q["place"], "")

    def test_story_has_a_topic_guess(self):
        now = s.now_utc()
        arts = [s.qualify({"title": "NASA telescope finds water on distant exoplanet", "url": "https://x.com/%d" % i,
                           "outlet": o, "time": now, "desc": ""}, now) for i, o in enumerate(["Nature", "AP", "Reuters"])]
        story = s.build_story(s.cluster(arts)[0], now)
        self.assertEqual(story["topic"], "Space")
        self.assertIn(story["topic"], topics.SCIENCE_TOPICS)

    def test_relevance_call_is_cheap(self):
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):   # never touches the network
            sent.append(json.loads(req.data))
            return Reply(json.dumps({"model": s.MODEL, "content": [{"type": "text", "text": "[0]"}]}).encode())

        arts = [{"title": "Astronomers find water on distant exoplanet", "outlet": "Reuters"}]
        with mock.patch.object(s, "ANTHROPIC_KEY", "test-key"), \
                mock.patch.object(s.urllib.request, "urlopen", fake_urlopen), mock.patch.object(s, "log", lambda *a: None):
            kept = s.ai_relevant(arts, {})
        self.assertEqual(kept, arts)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["thinking"], {"type": "disabled"})
        self.assertIn("science", sent[0]["messages"][0]["content"])


class NoIndiaOrPakistanOutlets(unittest.TestCase):
    def test_indian_and_pakistani_outlets_dropped(self):
        now = s.now_utc()
        for outlet, url in [("The Economic Times", "https://economictimes.indiatimes.com/x"), ("Dawn", "https://www.dawn.com/x"),
                            ("Someone", "https://www.example.in/x"), ("Someone", "https://tribune.com.pk/x")]:
            a = {"title": "Astronomers find water on distant exoplanet", "url": url, "outlet": outlet, "time": now}
            self.assertIsNone(s.qualify(a, now), outlet + " " + url)


class Launches(unittest.TestCase):
    def setUp(self):
        self.data = read_bytes(fixture("launches.json"))

    def test_parse_launches(self):
        got = s.parse_launches(self.data, now=FIXED_NOW)
        self.assertTrue(got and all(l["time"] > iso(FIXED_NOW) for l in got))
        self.assertEqual(len(got), 5)                                     # at most 5
        self.assertEqual([l["time"] for l in got], sorted(l["time"] for l in got))   # soonest first
        first = got[0]
        self.assertEqual(set(first), {"name", "rocket", "mission", "site", "time", "url"})
        self.assertEqual(first["rocket"], "Space Launch System")
        self.assertEqual(first["mission"], "Artemis III")
        self.assertEqual(first["site"], "Kennedy Space Center, FL, USA")
        self.assertEqual(first["time"], "2026-12-01T18:00:00Z")
        self.assertEqual(first["url"], "https://www.youtube.com/watch?v=artemis3")
        for l in got:
            self.assertNotIn("ll.thespacedevs.com/2.3.0", l["url"])
            self.assertTrue(l["url"] == "" or l["url"].startswith("https://"))
        by_mission = {l["mission"]: l["url"] for l in got}
        self.assertEqual(by_mission["Starlink Group 12-7"], "https://www.spacex.com/launches/sl-12-7")
        self.assertEqual(by_mission["Galileo L14"], "https://www.esa.int/galileo-l14")   # link on the mission
        self.assertEqual(by_mission["Rocket Lab Mission 71"], "")    # no page link at all: "", never the API URL
        self.assertEqual(by_mission["Progress MS-33"], "")           # only an API link: ""
        self.assertNotIn("Chang'e 7", [l["mission"] for l in got])        # past launch dropped
        self.assertNotIn("PSLV", [l["rocket"] for l in got])               # no date: dropped
        electron = next(l for l in got if l["rocket"] == "Electron")
        self.assertEqual(electron["mission"], "Rocket Lab Mission 71")     # no mission object: from the name

    def test_coarse_net_precision_dropped(self):
        got = s.parse_launches(self.data, now=FIXED_NOW)
        self.assertNotIn("Vulcan", [l["rocket"] for l in got])            # net_precision "Month": no made-up hour
        doc = json.loads(self.data)
        doc["results"] = [r for r in doc["results"] if r["name"].startswith("Vulcan")]
        self.assertEqual(len(doc["results"]), 1)
        base = doc["results"][0]
        for abbrev in ("Month", "Quarter", "Year", "Half", "Decade", "Season", "Unknown", "TBD"):
            for np in ({"name": abbrev, "abbrev": abbrev, "id": 9}, abbrev):
                base["net_precision"] = np
                self.assertEqual(s.parse_launches(json.dumps(doc).encode(), now=FIXED_NOW), [], abbrev)
        for abbrev in ("Second", "Minute", "Hour", "HR", "Day"):
            base["net_precision"] = {"name": abbrev, "abbrev": abbrev, "id": 1}
            self.assertEqual(len(s.parse_launches(json.dumps(doc).encode(), now=FIXED_NOW)), 1, abbrev)
        base["net_precision"] = None                                       # absent/null: kept
        self.assertEqual(len(s.parse_launches(json.dumps(doc).encode(), now=FIXED_NOW)), 1)

    def test_parse_launches_rejects_bad_bodies(self):
        self.assertIsNone(s.parse_launches(b"<html><body>Rate limited</body></html>", now=FIXED_NOW))
        self.assertIsNone(s.parse_launches(b'{"detail": "Request was throttled."}', now=FIXED_NOW))
        self.assertIsNone(s.parse_launches(b"", now=FIXED_NOW))
        self.assertEqual(s.parse_launches(b'{"results": []}', now=FIXED_NOW), [])

    def test_upcoming_kept_when_api_fails(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "science_upcoming.json")
            s.write_upcoming(s.parse_launches(self.data, now=FIXED_NOW), path)
            before = read_bytes(path)
            self.assertEqual(len(json.loads(before)["launches"]), 5)
            s.write_upcoming(s.parse_launches(b"<!doctype html><title>502</title>", now=FIXED_NOW), path)
            self.assertEqual(read_bytes(path), before)
            s.write_upcoming(None, path)
            self.assertEqual(read_bytes(path), before)

    def test_upcoming_file_shape(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "science_upcoming.json")
            s.write_upcoming(s.parse_launches(self.data, now=FIXED_NOW), path)
            doc = json.loads(read_text(path))
            self.assertEqual(set(doc), {"updated", "launches"})
            self.assertRegex(doc["updated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_launch_fetch_failure_never_raises(self):
        def boom(*a, **k):
            raise OSError("network down")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "science_upcoming.json")
            with open(path, "w") as f:
                f.write('{"updated": "x", "launches": []}\n')
            before = read_bytes(path)
            with mock.patch.object(s, "http_get", boom), mock.patch.object(s, "UPCOMING", path), \
                    mock.patch.object(s, "log", lambda *a: None):
                s.update_launches(FIXED_NOW)   # must not raise
            self.assertEqual(read_bytes(path), before)

    def test_launch_url_is_the_free_upcoming_endpoint(self):
        self.assertEqual(s.LAUNCHES_URL, "https://ll.thespacedevs.com/2.3.0/launches/upcoming/?limit=10&mode=normal")


class ScienceStudies(unittest.TestCase):
    def test_studies_come_from_research_sources(self):
        self.assertTrue({"Nature", "Science", "The Lancet"} <= set(s.STUDY_HOME))
        self.assertEqual(set(s.STUDY_HOME), {"Nature", "Science", "Cell", "The Lancet", "NEJM", "PNAS", "arXiv"})
        for name, url, home in s.STUDY_SOURCES:
            self.assertIsNotNone(s.place_for_iso2(home), name)
        self.assertIn("research", s.STUDY_DEFINITION)
        self.assertNotIn("economy", s.STUDY_DEFINITION)
        self.assertEqual(s.STUDY_DAYS, 7)

    def test_study_marked_with_topic(self):
        now = s.now_utc()
        q = s.qualify_study({"title": "Gene therapy restores hearing in children with inherited deafness",
                             "url": "https://www.thelancet.com/x", "outlet": "The Lancet", "time": now - timedelta(days=1)}, now)
        st = s.build_study(q, now)
        self.assertEqual(st["kind"], "study")
        self.assertEqual(st["outlets"], ["The Lancet"])
        self.assertIn(st["topic"], topics.SCIENCE_TOPICS)

    def test_journals_picked_before_preprints(self):
        now = s.now_utc()

        def study(inst, i, age):
            return s.build_study(s.qualify_study({"title": "Paper number %d on dark matter in galaxies" % i,
                                                  "url": "https://x.org/%s/%d" % (inst, i), "outlet": inst,
                                                  "time": now - timedelta(days=age)}, now), now)
        arxiv = [study("arXiv", i, 0) for i in range(20)]
        nature = [study("Nature", 100 + i, 3) for i in range(3)]
        picked = s.pick_studies(arxiv + nature)
        self.assertEqual(len(picked), s.MAX_STUDIES)
        for x in nature:
            self.assertIn(x, picked)

    def test_study_check_prompt_is_about_science(self):
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data))
            return Reply(json.dumps({"content": [{"type": "text", "text": "[0]"}]}).encode())

        items = [{"title": "A new class of antibiotics kills resistant bacteria", "outlet": "Nature"}]
        with mock.patch.object(s, "ANTHROPIC_KEY", "test-key"), \
                mock.patch.object(s.urllib.request, "urlopen", fake_urlopen), mock.patch.object(s, "log", lambda *a: None):
            self.assertEqual(s.ai_is_study(items, {}), items)
        prompt = sent[0]["messages"][0]["content"]
        self.assertIn("science", prompt.lower())
        self.assertNotIn("economics", prompt.lower())


if __name__ == "__main__":
    unittest.main()
