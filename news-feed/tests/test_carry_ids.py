"""A story keeps last run's id only when most of its articles came from that story."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_science  # noqa: E402
import fetch_tech  # noqa: E402

OLD = [{"auto": True, "id": "auto-old", "coverage": [{"o": "AP", "h": "Quakes are coincidence"}, {"o": "NBC", "h": "Quakes coincidence"},
                                                     {"o": "Fox News", "h": "7.4 quake strikes Alaska"}]}]


def story(*cov):
    return {"id": "auto-new", "score": 10, "coverage": [{"o": o, "h": h} for o, h in cov]}


class CarryIds(unittest.TestCase):
    def test_one_shared_article_is_not_enough(self):
        for m in (fetch_science, fetch_tech):
            s = story(("Fox News", "7.4 quake strikes Alaska"), ("USA Today", "Alaska tsunami warning"), ("LA Times", "Alaska quake"))
            m.carry_ids([s], OLD)
            self.assertEqual(s["id"], "auto-new", m.__name__)

    def test_mostly_the_same_story_keeps_its_id(self):
        for m in (fetch_science, fetch_tech):
            s = story(("AP", "Quakes are coincidence"), ("NBC", "Quakes coincidence"), ("CBS", "Quakes not linked"))
            m.carry_ids([s], OLD)
            self.assertEqual(s["id"], "auto-old", m.__name__)


if __name__ == "__main__":
    unittest.main()
