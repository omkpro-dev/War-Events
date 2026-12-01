"""The headline check must read Claude's reply even when it is cut off or wrapped in prose, and say so when it can't."""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_science  # noqa: E402
import fetch_tech  # noqa: E402


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def run(mod, text, stop="end_turn"):
    logs, sent = [], []

    def fake_urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return Reply(json.dumps({"model": mod.MODEL, "stop_reason": stop, "content": [{"type": "text", "text": text}]}).encode())

    arts = [{"title": f"Headline number {n}", "outlet": "Reuters"} for n in range(4)]
    cache = {}
    with mock.patch.object(mod, "ANTHROPIC_KEY", "k"), mock.patch.object(mod.urllib.request, "urlopen", fake_urlopen), \
            mock.patch.object(mod, "log", lambda m: logs.append(m)):
        kept = mod.ai_relevant(arts, cache)
    return [a["title"] for a in kept], cache, logs, sent


class RelevanceReply(unittest.TestCase):
    def test_cut_off_list_still_counts(self):
        for mod in (fetch_science, fetch_tech):
            kept, cache, _, _ = run(mod, "[0, 2", stop="max_tokens")
            self.assertEqual(kept, ["Headline number 0", "Headline number 2"], mod.__name__)
            self.assertEqual(len(cache), 4)

    def test_list_in_a_code_block(self):
        for mod in (fetch_science, fetch_tech):
            kept, _, _, _ = run(mod, "Here they are:\n```json\n[\n  1,\n  3\n]\n```")
            self.assertEqual(kept, ["Headline number 1", "Headline number 3"], mod.__name__)

    def test_unreadable_reply_is_logged_and_nothing_cached(self):
        for mod in (fetch_science, fetch_tech):
            kept, cache, logs, _ = run(mod, "I cannot decide which belong.")
            self.assertEqual(cache, {})
            self.assertEqual(len(kept), 4)                       # the keyword filter decides for now
            self.assertTrue(any("unreadable" in m and "I cannot decide" in m for m in logs), logs)

    def test_structured_reply(self):
        for mod in (fetch_science, fetch_tech):
            kept, _, _, sent = run(mod, '{"keep": [3, 1]}')
            self.assertEqual(kept, ["Headline number 1", "Headline number 3"], mod.__name__)
            fmt = sent[0]["output_config"]["format"]
            self.assertEqual(fmt["type"], "json_schema")
            self.assertEqual(fmt["schema"]["required"], ["keep"])

    def test_room_for_a_full_answer(self):
        for mod in (fetch_science, fetch_tech):
            _, _, _, sent = run(mod, "[]")
            self.assertGreaterEqual(sent[0]["max_tokens"], 1000)


if __name__ == "__main__":
    unittest.main()
