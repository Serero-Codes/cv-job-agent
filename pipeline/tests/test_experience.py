"""0-2 years experience filter."""
from __future__ import annotations

import unittest

from pipeline.common import filters
from pipeline.common.experience import required_experience


class ExperienceTests(unittest.TestCase):
    def years(self, text):
        req = required_experience(text)
        return None if req is None else (req.min_years, req.max_years)

    def test_parsing(self):
        self.assertEqual(self.years("0-2 years experience in software development"), (0, 2))
        self.assertEqual(self.years("Experience: 1 to 2 years"), (1, 2))
        self.assertEqual(self.years("Minimum of 3 years' experience with C#"), (3, None))
        self.assertEqual(self.years("5+ years of experience required"), (5, None))
        self.assertEqual(self.years("two (2) years relevant experience"), (2, 2))
        self.assertEqual(self.years("Up to 2 years of experience"), (0, 2))
        self.assertEqual(self.years("No experience required, training provided"), (0, 0))

    def test_ignores_non_experience_numbers(self):
        self.assertIsNone(self.years("12 month contract. Degree in IT. Python and SQL."))
        self.assertIsNone(self.years("3 year degree in Computer Science"))
        self.assertEqual(self.years("3 year degree and 1 year experience with SQL"), (1, 1))

    def test_strictest_requirement_wins(self):
        self.assertEqual(self.years("1 year SQL experience; 4+ years experience with Java"), (4, None))

    def test_experience_check(self):
        self.assertTrue(filters.experience_check("Software Developer", "0 - 2 years experience")[0])
        self.assertFalse(filters.experience_check("Junior Developer", "Minimum 3 years experience")[0])
        self.assertTrue(filters.experience_check("Graduate Developer", "Python, SQL")[0])
        self.assertEqual(filters.experience_check("Software Developer", "Python, SQL")[1], "experience_unknown")

    def test_unlabelled_titles_pass_card_filter(self):
        self.assertTrue(filters.accept("Software Developer", "Midrand")[0])
        self.assertEqual(filters.accept("Intermediate Software Developer", "Midrand")[1], "seniority")


if __name__ == "__main__":
    unittest.main()
