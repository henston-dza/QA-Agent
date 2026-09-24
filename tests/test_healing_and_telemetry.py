import os
import unittest
from unittest.mock import patch
from qa_agent.logic.self_healing import LocatorHealer, LocatorHint


class FakeLocator:
    def __init__(self, exists):
        self._exists = exists

    def count(self):
        return 1 if self._exists else 0

    def is_visible(self):
        return self._exists

    def nth(self, idx):
        return self

    @property
    def first(self):
        return self


class FakePage:
    def __init__(self):
        self._healing_events = []

    def evaluate(self, script):
        return [
            {"index": 0, "id": "btn-wrong", "name": "wrong", "role": "button", "label": "wrong", "text": "wrong", "type": "submit"},
            {"index": 1, "id": "btn-submit", "name": "submit", "role": "button", "label": "Register", "text": "Submit", "type": "submit"}
        ]

    def locator(self, selector):
        if selector == 'input, button, select, textarea, a, [role="button"]':
            return FakeLocator(True)
        return FakeLocator(False)

    def get_by_label(self, label, exact=False): return self.locator("")

    def get_by_role(self, role, name="", exact=False): return self.locator("")


class HealingTelemetryTests(unittest.TestCase):
    def test_healing_emits_semantic_event(self):
        page = FakePage()
        hint = LocatorHint(selector="#btn-wrong-selector", label="Register", role="button", name="submit")
        with patch.dict(os.environ, {"HEALING_CONFIDENCE_THRESHOLD": "0.80"}, clear=False):
            healed = LocatorHealer().locate(page, hint, on_heal=lambda e: page._healing_events.append(e))
        self.assertIsNotNone(healed)
        self.assertTrue(page._healing_events)
        evt = page._healing_events[-1]
        self.assertEqual(evt["original_locator"], "#btn-wrong-selector")
        self.assertNotEqual(evt["healed_locator"], evt["original_locator"])
        self.assertNotEqual(evt["strategy"], "configured_selector_or_direct_fallback")
        self.assertTrue(evt["success"])
        self.assertGreaterEqual(evt["confidence"], 0.80)
        self.assertTrue(evt["timestamp"])

    def test_low_confidence_semantic_candidate_is_rejected(self):
        page = FakePage()
        hint = LocatorHint(selector="#missing", role="button")
        with patch.dict(os.environ, {"HEALING_CONFIDENCE_THRESHOLD": "0.99"}, clear=False):
            healed = LocatorHealer().locate(page, hint, on_heal=lambda e: page._healing_events.append(e))
        self.assertIsNone(healed)
        semantic_events = [e for e in page._healing_events if e["strategy"] == "semantic_matching"]
        self.assertTrue(semantic_events)
        self.assertFalse(semantic_events[0]["success"])
        self.assertLess(semantic_events[0]["confidence"], 0.99)


if __name__ == '__main__':
    unittest.main()
