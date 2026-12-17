"""Monthly tabs, receipt dates, same-day Replace / Add qty."""

from datetime import date
from zoneinfo import ZoneInfo

import gspread
from gspread.utils import a1_to_rowcol

from intake_bot.sheet import HEADER, Sheet


class FakeWorksheet:
    def __init__(self, title):
        self.title, self.rows, self.col_count = title, [], len(HEADER)
        self.id = abs(hash(title)) % 10**9
        self.book = None

    def row_values(self, n):
        return self.rows[n - 1] if len(self.rows) >= n else []

    def add_cols(self, n):
        self.col_count += n

    def update_notes(self, notes):
        pass

    def freeze(self, rows=None, cols=None):
        pass

    def get_all_records(self, expected_headers=None):
        head = self.rows[0] if self.rows else HEADER
        if expected_headers is not None and not all(h in head for h in expected_headers):   # as gspread does
            raise gspread.GSpreadException("the given 'expected_headers' contains unknown headers: "
                                           f"{set(expected_headers) - set(head)}")
        return [dict(zip(head, r)) for r in self.rows[1:]]

    def append_row(self, values, value_input_option=None):
        self.rows.append(list(values))

    def clear(self):
        self.rows = []

    def format(self, ranges, fmt):
        pass

    def delete_rows(self, index):
        del self.rows[index - 1]

    def update_title(self, title):
        if self.book is not None:
            self.book.tabs[title] = self.book.tabs.pop(self.title)
        self.title = title

    def update(self, values, range_name, value_input_option=None):
        row, col = a1_to_rowcol(range_name)
        while len(self.rows) < row:
            self.rows.append([""] * len(HEADER))
        if len(values) == 1 and len(values[0]) == 1:
            self.rows[row - 1][col - 1] = values[0][0]
            return
        for i, v in enumerate(values):
            while len(self.rows) < row + i:
                self.rows.append([""] * len(HEADER))
            self.rows[row - 1 + i] = list(v)


class FakeBook:
    def __init__(self):
        self.tabs = {}
        self.id = "FAKE_SHEET_ID"

    def worksheet(self, title):
        if title not in self.tabs:
            raise gspread.WorksheetNotFound(title)
        return self.tabs[title]

    def worksheets(self):
        return list(self.tabs.values())

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = FakeWorksheet(title)
        self.tabs[title].book = self
        return self.tabs[title]


class FakeSheet(Sheet):
    def __init__(self, day):
        self.book, self.prefix, self._tabs, self.day = FakeBook(), "Intake", {}, day
        self.tz = ZoneInfo("Asia/Jakarta")

    def today(self):
        return self.day


def receipt(sheet, intake_id, sku, qty=1):
    return {"intake_id": intake_id, "preview_sku": sku, "quantity": qty, "receipt_date": sheet.today().isoformat()}


def test_rows_go_to_this_months_tab_and_a_new_month_starts_a_new_tab():
    s = FakeSheet(date(2026, 11, 30))
    s.append(receipt(s, "a", "SRPD53K1"))
    s.day = date(2026, 12, 1)
    s.append(receipt(s, "b", "SRPD53K1"))
    assert set(s.book.tabs) == {"Intake 2026-11", "Intake 2026-12"}
    assert s.book.tabs["Intake 2026-11"].rows[0] == HEADER
    assert [r["intake_id"] for r in s.book.tabs["Intake 2026-11"].get_all_records()] == ["a"]
    assert [r["intake_id"] for r in s.book.tabs["Intake 2026-12"].get_all_records()] == ["b"]


def test_same_sku_check_is_today_only():
    s = FakeSheet(date(2026, 11, 19))
    s.append(receipt(s, "yesterday", "SRPD53K1"))
    s.current().rows[1][HEADER.index("receipt_date")] = "2026-11-18"
    assert s.same_sku_today("SRPD53K1") == []          # earlier date = new receipt, no question
    s.append(receipt(s, "today", "srpd53k1"))
    [hit] = s.same_sku_today("SRPD53K1")
    assert (hit["intake_id"], hit["_row"]) == ("today", 3)


def test_replace_overwrites_the_row_in_place():
    s = FakeSheet(date(2026, 11, 19))
    s.append(receipt(s, "first", "X1", 1))
    s.append(receipt(s, "other", "X2", 1))
    [hit] = s.same_sku_today("X1")
    s.replace(hit["_row"], receipt(s, "second", "X1", 3))
    assert [(r["intake_id"], r["quantity"]) for r in s.current().get_all_records()] == [("second", 3), ("other", 1)]


def test_add_quantity_adds_to_the_row_and_notes_it():
    s = FakeSheet(date(2026, 11, 19))
    s.append(receipt(s, "first", "X1", 1))
    [hit] = s.same_sku_today("X1")
    assert s.add_quantity(hit, 2, "+2 (second)") == 3
    [row] = s.current().get_all_records()
    assert (row["intake_id"], row["quantity"], row["notes"]) == ("first", 3, "+2 (second)")


def test_name_clash_check_spans_earlier_months():
    from intake_bot.catalog import Catalog
    from intake_bot.item import ItemFields, auto_descriptor, to_import_row
    C = Catalog.load()
    ac = dict(type="watch", brand="Alexandre Christie", ref_code="1007", strap_type="Stainless St.",
              strap_color="Black", case_color="Black", gender="Gents", supplied_price=950_000)
    s = FakeSheet(date(2026, 11, 10))
    s.append({**to_import_row(C, ItemFields(**ac)), "intake_id": "A-white", "photo_dial_color": "White",
              "receipt_date": "2026-11-10"})
    s.book.add_worksheet("Legend", 1, 1)          # not a month tab: ignored
    s.day = date(2026, 12, 3)                      # new month, empty tab
    blue = ItemFields(**ac, photo_dial_color="Blue")
    clashes = s.similar(to_import_row(C, blue))
    assert [c["intake_id"] for c in clashes] == ["A-white"]
    new, text = auto_descriptor(C, blue, clashes)
    assert text == "diBLU"                         # so its SKU differs from model A's


def test_fresh_tab_renames_the_month_tab_and_starts_an_empty_one():
    sheet = FakeSheet(date(2026, 11, 26))
    sheet.append(receipt(sheet, "a", "SRPD53K1"))
    old, new = sheet.fresh_tab("Intake 2026-11 test")
    assert (old, new) == ("Intake 2026-11 test", "Intake 2026-11")
    assert sheet.current().get_all_records() == [] and len(sheet.book.tabs[old].get_all_records()) == 1
    assert sheet.same_sku_today("SRPD53K1") == [] and [w.title for w in sheet._month_tabs()] == ["Intake 2026-11"]
    old2, _ = sheet.fresh_tab("Intake 2026-11 test")          # a taken label gets a number
    assert old2 == "Intake 2026-11 test 2"
    old3, _ = sheet.fresh_tab()
    assert old3.startswith("Intake 2026-11 (old 26-11 ")


def test_reading_a_tab_with_an_older_header_extends_it_instead_of_failing():
    """A new column ships (barcode, bezel_color): a month tab nothing has written to yet must still
    be readable (revoke, history), not raise 'unknown headers'."""
    sheet = FakeSheet(date(2026, 12, 16))
    old = sheet.book.add_worksheet("Intake 2026-12", 1000, 10)
    old.rows = [HEADER[:-2], ["x"] * (len(HEADER) - 2)]
    old.rows[1][HEADER.index("intake_id")] = "20261216-aaaaaa-1"
    assert sheet.find_rows({"20261216-aaaaaa-1"})[0]["intake_id"] == "20261216-aaaaaa-1"
    assert old.rows[0] == HEADER                                   # header extended in place
    assert [r["intake_id"] for r in sheet._history()] == ["20261216-aaaaaa-1"]
