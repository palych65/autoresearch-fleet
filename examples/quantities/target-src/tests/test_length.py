import unittest

from quantities import format_length, parse_length


class TestLength(unittest.TestCase):
    def test_metres(self):
        self.assertEqual(parse_length("12 m"), 12.0)

    def test_kilometres(self):
        self.assertEqual(parse_length("5 km"), 5000.0)

    def test_rejects_nonsense(self):
        with self.assertRaises(ValueError):
            parse_length("a long way")

    def test_format(self):
        self.assertEqual(format_length(2500), "2.5 km")
        self.assertEqual(format_length(12), "12 m")


if __name__ == "__main__":
    unittest.main()
