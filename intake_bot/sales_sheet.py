"""Sales tabs in the same spreadsheet as the intake tabs.

"Sales YYYY-MM": one row per item sold, in the month of the sale's date (a
receipt from August goes to "Sales 2026-08" even if logged later).
"Profit": rewritten by the bot after every save or revoke: totals per month
and per day (pieces, revenue, cost, gross profit, margin), read straight
off the Sales tabs. Edits on the Profit tab are overwritten.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict

import gspread
from gspread.utils import rowcol_to_a1

from .sales import SALES_COLUMNS, Totals, totals

log = logging.getLogger(__name__)
PROFIT_TAB = "Profit"


class SalesBook:
    def __init__(self, book, prefix: str = "Sales"):
        self.book = book
        self.prefix = prefix
        self._pattern = re.compile(rf"^{re.escape(prefix)} (\d{{4}}-\d{{2}})$")

    def title(self, month: str) -> str:
        return f"{self.prefix} {month}"

    def tab(self, month: str) -> gspread.Worksheet:
        title = self.title(month)
        try:
            ws = self.book.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title=title, rows=1000, cols=len(SALES_COLUMNS))
            log.info("Started a new sales tab %r", title)
        first = ws.row_values(1)
        if not first:
            ws.update(values=[SALES_COLUMNS], range_name="A1", value_input_option="RAW")
            try:
                ws.freeze(rows=1)
            except Exception:
                pass
        elif first == SALES_COLUMNS[: len(first)] and len(first) < len(SALES_COLUMNS):
            ws.update(values=[SALES_COLUMNS], range_name="A1", value_input_option="RAW")
        elif first[: len(SALES_COLUMNS)] != SALES_COLUMNS:
            raise RuntimeError(f"Sales tab {title!r} has an unexpected header row. Rename that tab.")
        return ws

    def tab_url(self, month: str) -> str | None:
        try:
            return f"https://docs.google.com/spreadsheets/d/{self.book.id}/edit#gid={self.tab(month).id}"
        except Exception:
            return None

    def _tabs(self) -> list[gspread.Worksheet]:
        return sorted((w for w in self.book.worksheets() if self._pattern.match(w.title)), key=lambda w: w.title)

    def rows(self, month: str | None = None) -> list[dict]:
        """All sales rows (or one month's), each with "_ws" and "_row"."""
        out = []
        for ws in self._tabs():
            if month and ws.title != self.title(month):
                continue
            for i, r in enumerate(ws.get_all_records(expected_headers=SALES_COLUMNS)):
                out.append({**r, "_ws": ws, "_row": i + 2})
        return out

    def append(self, rows: list[dict]) -> str:
        """Rows of one sale; returns the tab title."""
        month = str(rows[0]["sold_on"])[:7]
        ws = self.tab(month)
        for r in rows:
            ws.append_row([r.get(c, "") for c in SALES_COLUMNS], value_input_option="RAW")
        return ws.title

    def find_receipt(self, receipt_no: str) -> list[dict]:
        if not receipt_no:
            return []
        return [r for r in self.rows() if str(r.get("receipt_no", "")).strip().upper() == receipt_no.upper()]

    def delete_sale(self, sale_id: str) -> int:
        found = [r for r in self.rows() if str(r.get("sale_id")) == sale_id]
        for r in sorted(found, key=lambda x: (x["_ws"].title, x["_row"]), reverse=True):
            r["_ws"].delete_rows(r["_row"])
        return len(found)

    # ---------- Profit tab ----------

    def refresh_profit(self) -> None:
        rows = self.rows()
        by_month: dict[str, list] = defaultdict(list)
        by_day: dict[str, list] = defaultdict(list)
        for r in rows:
            day = str(r.get("sold_on", ""))
            by_month[day[:7]].append(r)
            by_day[day].append(r)
        head = ["Sales", "Pcs", "Revenue", "Cost (known)", "Gross profit", "Margin %", "GP per pc",
                "Pcs without cost", "Pcs with estimated cost"]

        def line(label: str, t: Totals) -> list:
            costed = t.pcs - t.pcs_no_cost
            return [label, t.sales, t.pcs, round(t.revenue), round(t.cost), round(t.gross_profit),
                    round(t.margin, 1) if t.margin is not None else "",
                    round(t.gross_profit / costed) if costed else "", t.pcs_no_cost, t.estimated_pcs]

        out: list[list] = [
            ["Gross profit = qty × (selling price − unit cost), as in accounting (MDR fees not deducted). "
             "Rewritten by the bot after every sale; edits here are overwritten."],
            ["Cost: accounting average cost, else the bot's intake HBB, else estimated from the tag cipher. "
             "Pieces without a cost are left out of cost, profit and margin."],
            [],
            ["By month"] + head,
        ]
        months = [m for m in sorted(by_month, reverse=True) if m]
        out += [line(m, totals(by_month[m])) for m in months]
        out += [[], ["By day"] + head]
        out += [line(d, totals(by_day[d])) for d in sorted(by_day, reverse=True) if d]
        try:
            ws = self.book.worksheet(PROFIT_TAB)
            ws.clear()
        except gspread.WorksheetNotFound:
            ws = self.book.add_worksheet(title=PROFIT_TAB, rows=max(200, len(out) + 20), cols=len(head) + 1)
        ws.update(values=out, range_name="A1", value_input_option="RAW")
        try:
            ws.format("A4:J4", {"textFormat": {"bold": True}})
            day_head = 4 + len(months) + 2
            ws.format(f"A{day_head}:{rowcol_to_a1(day_head, len(head) + 1)}", {"textFormat": {"bold": True}})
        except Exception:
            pass
