import unittest

from inventory.pagination import page_count, paginate


class PaginateTests(unittest.TestCase):
    def test_first_page_starts_at_first_item(self):
        self.assertEqual(paginate(list(range(25)), 1, 10), list(range(10)))

    def test_last_page_is_partial(self):
        self.assertEqual(paginate(list(range(25)), 3, 10), [20, 21, 22, 23, 24])

    def test_page_past_the_end_is_empty(self):
        self.assertEqual(paginate(list(range(5)), 2, 10), [])

    def test_rejects_page_zero(self):
        with self.assertRaises(ValueError):
            paginate([1, 2, 3], 0)

    def test_rejects_non_positive_page_size(self):
        with self.assertRaises(ValueError):
            paginate([1, 2, 3], 1, 0)


class PageCountTests(unittest.TestCase):
    def test_exact_multiple(self):
        self.assertEqual(page_count(20, 10), 2)

    def test_partial_last_page(self):
        self.assertEqual(page_count(25, 10), 3)

    def test_empty(self):
        self.assertEqual(page_count(0, 10), 0)


if __name__ == "__main__":
    unittest.main()
