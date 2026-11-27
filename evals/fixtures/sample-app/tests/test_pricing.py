import unittest

from inventory.pricing import apply_discount, round_to_dollars


class DiscountTests(unittest.TestCase):
    def test_no_discount(self):
        self.assertEqual(apply_discount(1999, 0), 1999)

    def test_rounds_discount_down(self):
        self.assertEqual(apply_discount(999, 15), 850)

    def test_rejects_invalid_percent(self):
        with self.assertRaises(ValueError):
            apply_discount(100, 101)


class RoundingTests(unittest.TestCase):
    def test_rounds_below_half_down(self):
        self.assertEqual(round_to_dollars(249), 2)

    def test_rounds_above_half_up(self):
        self.assertEqual(round_to_dollars(251), 3)


if __name__ == "__main__":
    unittest.main()
