"""Claude's same-story check joins keyword groups of one story told in different words; it never splits a group,
never lumps a whole topic, and its past answers still apply when Claude is down."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import story_merge as sm  # noqa: E402


def g(*pairs):   # pairs of (key, outlet, title)
    return {"arts": [{"key": k, "outlet": o, "title": t, "time": "2026-12-01T10:00:00Z", "place": ""} for k, o, t in pairs],
            "tokens": [set(t.lower().split()) for _, _, t in pairs], "places": set()}


DART = [g(("a1", "Science", "When humans walloped an asteroid, we left a stadium-size crater")),
        g(("a2", "Smithsonian", "NASA slammed a spacecraft into an asteroid. New images show the result")),
        g(("a3", "USA Today", "First photos show how NASA's DART reshaped asteroid Dimorphos"))]
OTHER = g(("b1", "Reuters", "Pennsylvania reports 1,707 measles cases"))


def keys(groups):
    return sorted(sorted(a["key"] for a in x["arts"]) for x in groups)


class Merge(unittest.TestCase):
    def test_joins_what_claude_groups(self):
        cache = {}
        out = sm.merge_groups(DART + [OTHER], cache, ask=lambda lines: [[0, 1, 2]])
        self.assertEqual(keys(out), [["a1", "a2", "a3"], ["b1"]])

    def test_a_merged_group_keeps_tokens_and_places(self):
        out = sm.merge_groups(DART, {}, ask=lambda lines: [[0, 2]])
        joined = [x for x in out if len(x["arts"]) == 2][0]
        self.assertEqual(len(joined["tokens"]), 2)
        self.assertIsInstance(joined["places"], set)

    def test_past_answers_apply_when_claude_is_down(self):
        cache = {}
        sm.merge_groups(DART, cache, ask=lambda lines: [[0, 1, 2]])
        out = sm.merge_groups(DART, cache, ask=lambda lines: None)
        self.assertEqual(keys(out), [["a1", "a2", "a3"]])

    def test_not_asked_again_when_nothing_is_new(self):
        cache, calls = {}, []
        sm.merge_groups(DART, cache, ask=lambda lines: calls.append(1) or [])
        sm.merge_groups(DART, cache, ask=lambda lines: calls.append(1) or [])
        self.assertEqual(len(calls), 1)

    def test_a_new_headline_triggers_a_new_ask(self):
        cache, calls = {}, []
        sm.merge_groups(DART, cache, ask=lambda lines: calls.append(1) or [])
        sm.merge_groups(DART + [OTHER], cache, ask=lambda lines: calls.append(1) or [])
        self.assertEqual(len(calls), 2)

    def test_bad_answers_are_ignored(self):
        for answer in (None, "nonsense", [[0]], [[0, 99]], [[-1, 0]], [["0", "1"]], [list(range(3))] * 0):
            out = sm.merge_groups(DART, {}, ask=lambda lines, a=answer: a)
            self.assertEqual(len(out), len(DART) if answer != [[0, 1]] else 2, answer)

    def test_a_huge_lump_is_refused(self):
        many = [g((f"k{i}", f"Outlet {i}", f"Climate story number {i} about something")) for i in range(12)]
        out = sm.merge_groups(many, {}, ask=lambda lines: [list(range(12))])
        self.assertEqual(len(out), 12)

    def test_groups_already_at_three_outlets_are_still_offered(self):
        big = g(("c1", "AP", "Ebola vaccine trial starts"), ("c2", "NPR", "Ebola vaccines tested"), ("c3", "DW", "Ebola trial"))
        seen = []
        sm.merge_groups([big] + DART, {}, ask=lambda lines: seen.extend(lines) or [])
        self.assertEqual(len(seen), 4)

    def test_prompt_lines_name_the_outlet(self):
        seen = []
        sm.merge_groups(DART, {}, ask=lambda lines: seen.extend(lines) or [])
        self.assertIn("(Science)", seen[0])
        self.assertTrue(seen[0].startswith("0. "))


class Parse(unittest.TestCase):
    def test_parse_reply(self):
        self.assertEqual(sm.parse_groups('Here: [[0, 2], [5, 7, 9]]'), [[0, 2], [5, 7, 9]])
        self.assertEqual(sm.parse_groups("```json\n[]\n```"), [])
        self.assertIsNone(sm.parse_groups("no idea"))


if __name__ == "__main__":
    unittest.main()
