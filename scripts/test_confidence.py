"""Tests for confidence.py: how sure a difference between two rates is, on made-up matches where the answer is easy
to see."""

from __future__ import annotations

import math
import unittest

from confidence import CLEAR, LIKELY, MIN_MATCHES, Difference, Rate, compare


def apart(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> Difference:
    """a's matches (hits, tries) against b's, in different matches."""
    return compare([(h, t, 0, 0) for h, t in a] + [(0, 0, h, t) for h, t in b])


class TestCompare(unittest.TestCase):
    def test_the_same_rate_is_no_difference(self):
        diff = apart([(5, 10)] * 6, [(5, 10)] * 6)
        self.assertEqual(diff.gap, 0)
        self.assertEqual(diff.z, 0)
        self.assertIsNone(diff.confidence)

    def test_a_big_steady_gap_is_clear(self):
        diff = apart([(8, 10)] * 6, [(3, 10)] * 6)
        self.assertAlmostEqual(diff.gap, 0.5)
        self.assertGreater(diff.z, CLEAR)
        self.assertEqual(diff.confidence, "clear")
        self.assertEqual((diff.a, diff.b), (Rate(48, 60, 6), Rate(18, 60, 6)))
        self.assertLess(apart([(3, 10)] * 6, [(8, 10)] * 6).z, -CLEAR)  # the other way round: negative

    def test_a_small_gap_over_few_tries_could_be_chance(self):
        self.assertIsNone(apart([(3, 5)] * 3, [(2, 5)] * 3).confidence)

    def test_too_few_matches_says_nothing(self):
        diff = apart([(9, 10)] * (MIN_MATCHES - 1), [(1, 10)] * 6)
        self.assertIsNone(diff.z)
        self.assertIsNone(diff.confidence)
        self.assertEqual(compare([]).gap, 0)

    def test_a_share_is_never_surer_than_counting_each_try(self):
        """Every match exactly on its rate has no spread between matches: the tries themselves still have one."""
        diff = apart([(5, 5)] * 4, [(0, 5)] * 4)
        self.assertTrue(math.isfinite(diff.z))
        pa, pb = 21 / 22, 1 / 22  # one hit and one miss added to each side
        self.assertAlmostEqual(diff.z, 1 / math.sqrt(pa * (1 - pa) / 22 + pb * (1 - pb) / 22))

    def test_a_count_with_no_spread_says_nothing(self):
        """Kills per round can't be checked try by try: with no spread between matches there's nothing to go on."""
        self.assertIsNone(compare([(2, 2, 0, 0)] * 4 + [(0, 0, 1, 2)] * 4, share=False).z)

    def test_matches_that_swing_are_less_sure_than_their_rounds_alone(self):
        """All or nothing from one match to the next: the rounds of a match go together, so the same totals spread
        evenly over the matches would be surer."""
        swings = apart([(10, 10), (0, 10)] * 4, [(2, 10)] * 8)
        steady = apart([(5, 10)] * 8, [(2, 10)] * 8)
        self.assertEqual(swings.gap, steady.gap)
        self.assertLess(swings.z, steady.z)

    def test_the_same_matches_on_both_sides(self):
        """You and your teammates in the same rounds: the matches pair up."""
        diff = compare([(6, 10, 20, 40)] * 8)
        self.assertEqual((diff.a.matches, diff.b.matches), (8, 8))
        self.assertAlmostEqual(diff.gap, 0.1)
        self.assertIn(diff.confidence, (None, "likely", "clear"))

    def test_likely_is_between_chance_and_clear(self):
        self.assertLess(LIKELY, CLEAR)
        self.assertEqual(Difference(Rate(1, 2, 3), Rate(1, 2, 3), LIKELY).confidence, "likely")
        self.assertEqual(Difference(Rate(1, 2, 3), Rate(1, 2, 3), -CLEAR).confidence, "clear")
        self.assertIsNone(Difference(Rate(1, 2, 3), Rate(1, 2, 3), LIKELY - 0.01).confidence)


if __name__ == "__main__":
    unittest.main()
