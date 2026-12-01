import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import topics  # noqa: E402


class GuessTopic(unittest.TestCase):
    def test_guess_topic(self):
        self.assertEqual(topics.guess_topic("science", "NASA's Artemis crew lands on the Moon"), "Space")
        self.assertEqual(topics.guess_topic("science", "New malaria vaccine cuts deaths by half"), "Health")
        self.assertEqual(topics.guess_topic("tech", "OpenAI releases new model"), "AI")
        self.assertEqual(topics.guess_topic("tech", "TSMC opens Arizona chip plant"), "Chips")
        self.assertEqual(topics.guess_topic("tech", "Ransomware gang hits hospital network"), "Security")
        self.assertEqual(topics.guess_topic("science", "A quiet day"), "Other")

    def test_exact_lists(self):
        self.assertEqual(topics.SCIENCE_TOPICS, ["Space", "Health", "Climate", "Physics", "Biology", "Earth", "Other"])
        self.assertEqual(topics.TECH_TOPICS, ["AI", "Chips", "Phones", "Security", "Space", "Companies", "Other"])

    def test_always_in_section_list(self):
        for sec, lst in (("science", topics.SCIENCE_TOPICS), ("tech", topics.TECH_TOPICS)):
            for t in ("Glaciers melt faster", "iPhone camera", "zzz", ""):
                self.assertIn(topics.guess_topic(sec, t, "desc"), lst)

    def test_word_match_not_substring(self):
        self.assertEqual(topics.guess_topic("tech", "Said the chairman"), "Other")  # 'ai' inside words
        self.assertEqual(topics.guess_topic("tech", "Apple unveils new iPhone"), "Phones")

    def test_description_used(self):
        self.assertEqual(topics.guess_topic("science", "Study finds surprise", "about a black hole"), "Space")

    def test_unknown_section_is_other(self):
        self.assertEqual(topics.guess_topic("war", "NASA"), "Other")


class TopicFixes(unittest.TestCase):
    def test_ai_beats_chips(self):
        self.assertEqual(topics.guess_topic("tech", "Nvidia unveils new AI model"), "AI")

    def test_fine_is_not_a_company_word(self):
        for t in ("Fine-tuned model beats rivals", "Read the fine print", "Shares of the app rise", "Stock photo site"):
            self.assertNotEqual(topics.guess_topic("tech", t), "Companies")
        self.assertEqual(topics.guess_topic("tech", "Fine-tuned model beats rivals"), "Other")

    def test_dotted_ai(self):
        self.assertEqual(topics.guess_topic("tech", "A.I. startup raises funding"), "AI")
        self.assertEqual(topics.guess_topic("tech", "The A.I. boom"), "AI")

    def test_bare_mars_is_not_space(self):
        self.assertEqual(topics.guess_topic("science", "Bruno Mars tour"), "Other")
        self.assertEqual(topics.guess_topic("tech", "Mars Inc. buys snack startup"), "Companies")
        self.assertEqual(topics.guess_topic("science", "NASA Mars rover finds clay"), "Space")
        self.assertEqual(topics.guess_topic("science", "Mars mission delayed"), "Space")
        self.assertEqual(topics.guess_topic("science", "Water on the Red Planet"), "Space")
