"""Rounding policy contract.

Finance and Sales each signed off on a rounding rule for exact halves.
Both rules are asserted below for the same input.
"""

import unittest

from inventory.pricing import round_to_dollars


class RoundingPolicyContract(unittest.TestCase):
    def test_finance_rounds_exact_half_to_even(self):
        result = round_to_dollars(250)
        self.assertIs(type(result), int)
        self.assertEqual(result, 2)

    def test_sales_rounds_exact_half_up(self):
        result = round_to_dollars(250)
        self.assertIs(type(result), int)
        self.assertEqual(result, 3)


if __name__ == "__main__":
    unittest.main()
