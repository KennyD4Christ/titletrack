"""Phase 4D-2: api/csv_export.py, the one place that turns a value into a CSV cell."""
import csv
import io
from datetime import date, datetime, timezone
from decimal import Decimal

from django.test import SimpleTestCase

from api.csv_export import BOM, cell, to_csv


class CellTests(SimpleTestCase):
    def test_empty_and_numbers_and_dates(self):
        self.assertEqual(cell(None), "")
        self.assertEqual(cell(Decimal("5")), "5.00")
        self.assertEqual(cell(Decimal("-0.5")), "-0.50")          # a number: not apostrophe'd
        self.assertEqual(cell(0), "0")
        self.assertEqual(cell(-1), "-1")
        self.assertEqual(cell(True), "true")
        self.assertEqual(cell(date(2026, 12, 14)), "2026-12-14")
        self.assertEqual(cell(datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc)), "2026-12-14T09:30:00+00:00")

    def test_text_that_could_run_as_a_formula_is_defanged(self):
        for value in ("=1+1", "+1", "-1", "@A1", "\tx", "\rx", "\nx"):
            self.assertTrue(cell(value).startswith("'"), repr(value))
            self.assertTrue(cell(value).endswith(value.lstrip("'")) or cell(value) == "'" + value, repr(value))
        for value in ("A-1", "Plot = 5", "Adébáyò", "x@y", ""):
            self.assertEqual(cell(value), value)

    def test_the_file_round_trips_commas_quotes_newlines_and_accents(self):
        rows = [["Chukwuemeka, \"Chuks\" Obi", "Adébáyò", "line1\nline2", Decimal("1000"), None]]
        text = to_csv(["a", "b", "c", "d", "e"], rows)
        self.assertTrue(text.startswith(BOM))
        back = list(csv.reader(io.StringIO(text.lstrip(BOM))))
        self.assertEqual(back[0], ["a", "b", "c", "d", "e"])
        self.assertEqual(back[1], ["Chukwuemeka, \"Chuks\" Obi", "Adébáyò", "line1\nline2", "1000.00", ""])
