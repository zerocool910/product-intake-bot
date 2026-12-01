"""Telegram side of sales: sales mode, typed sales, receipt photos, the sale
card (✅ Save writes to the Sales tab at once), corrections, revoke, laba.

Mixed into IntakeBot; uses its store, sheet, master, vision and helpers.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import date, datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.constants import ParseMode

from .master import MasterUnavailable
from .sales import (Sale, SalesConfig, Totals, apply_correction, fill_cost, from_receipt,
                    is_sale_text, new_sale_id, parse_profit_query, parse_sale, resolve_line, to_rows, totals)
from .sales_sheet import SalesBook
from .store import SaleRecord, SalesStore

log = logging.getLogger(__name__)
e = html.escape

SALES_END_LABEL = "⏹ End sales"
PROFIT_LABEL = "📊 Laba hari ini"
_RECEIPT_WORDS = re.compile(r"^\s*/?(?:jual|terjual|sale|sold|penjualan|struk|nota|receipt)(?![\w])", re.IGNORECASE)

SALES_HELP = (
    "One message per sale, e.g.\n"
    "<code>jual SRPD53K1 1.850.000 qris</code>\n"
    "<code>jual AC1007SS02C02G x2 900.000 cash</code>\n"
    "<code>jual 4901234567894 1.200.000 shopee id</code>\n"
    "Several items: one per line (or separated by \" / \"), payment and customer on their own lines:\n"
    "<code>jual SRPD53K1 1.850.000\nAC 1044 rose gold 1.180.000\nqris 2.000.000 + cash 1.030.000\n"
    "cust Budi 0812…</code>\n"
    "• Product: Kode Barang, barcode, or brand + model (+ colours).\n"
    "• Price: what the customer paid per piece. Qty: <code>x2</code> / <code>2pcs</code>, else 1.\n"
    "• Channel (default Outlet Toko): <code>ctwa</code>, <code>ctwa my</code>, <code>shopee id</code> / "
    "<code>my</code> / <code>sg</code> / <code>ph</code>. <code>reseller</code> = Wholesale.\n"
    "• Payment (default cash): <code>cash</code> <code>bca</code> <code>mandiri</code> <code>bri</code> "
    "<code>cc</code> <code>debit</code> <code>qris</code> <code>midtrans</code>; split with <code>+</code>.\n"
    "• Other day: <code>tgl 28</code>. Receipt number: <code>struk 2026…</code>.\n"
    "📸 Or send a photo of the receipt.\n"
    "Fix by replying to the card: <code>1 900.000</code>, <code>1 x2</code>, <code>1 SRPD53K1</code>, "
    "<code>1 cost 450.000</code>, <code>hapus 2</code>, <code>tambah …</code>, <code>qris</code>, "
    "<code>shopee id</code>, <code>tgl 28</code>.\n"
    "📊 <code>laba</code> (today), <code>laba kemarin</code>, <code>laba 28</code>, <code>laba bulan ini</code>, "
    "<code>laba nov</code>."
)


def _rp(v: float | None) -> str:
    return "—" if v is None else f"Rp{v:,.0f}"


class SalesMixin:
    SALES_KEYS = ReplyKeyboardMarkup([[PROFIT_LABEL, SALES_END_LABEL]], resize_keyboard=True, is_persistent=True)

    def _init_sales(self) -> None:
        self.sales_cfg = SalesConfig.load()
        self.sales_store = SalesStore(self.store)
        self.sales_prefix = getattr(self.s, "sales_worksheet", "Sales") or "Sales"

    def sales_book(self) -> SalesBook:
        return SalesBook(self.sheet.book, self.sales_prefix)

    def _today(self) -> date:
        return self.sheet.today()

    # ---------- mode ----------

    async def _start_sales(self, message: Message, user) -> None:
        if self.store.active_session(message.chat_id, user.id):
            await message.reply_text(
                "📦 Your intake session is still open. End it first (⏹ End intake), or record a sale without "
                "switching: type it starting with <code>jual</code>, or caption the receipt photo "
                "<code>jual</code>.", parse_mode=ParseMode.HTML)
            return
        self.sales_store.set_mode(message.chat_id, user.id, "sales")
        await message.reply_text(f"🧾 <b>Sales</b>\n\n{SALES_HELP}", parse_mode=ParseMode.HTML,
                                 reply_markup=self.SALES_KEYS)

    async def _end_sales(self, message: Message, user) -> None:
        self.sales_store.set_mode(message.chat_id, user.id, None)
        pending = self.sales_store.latest_pending(message.chat_id, user.id)
        note = (f"\n⏳ Sale <code>{e(pending.id)}</code> is not saved yet: its card still works."
                if pending else "")
        await message.reply_text(f"🧾 Sales mode off.{note}", parse_mode=ParseMode.HTML,
                                 reply_markup=ReplyKeyboardRemove())
        await self._profit(message, "day", self._today().isoformat())
        await self._show_menu(message, user.first_name)

    def _in_sales_mode(self, chat_id: int, user_id: int) -> bool:
        return (self.sales_store.mode(chat_id, user_id) == "sales"
                and not self.store.active_session(chat_id, user_id))

    # ---------- text ----------

    async def _sale_text(self, msg: Message, user, typed: str) -> bool:
        """True if the text was about sales (and handled)."""
        if typed == SALES_END_LABEL or typed.lower() in ("/endsales", "end sales", "selesai jual"):
            await self._end_sales(msg, user)
            return True
        if typed == PROFIT_LABEL:
            await self._profit(msg, "day", self._today().isoformat())
            return True
        if (q := parse_profit_query(typed, self._today())) is not None:
            await self._profit(msg, *q)
            return True
        if re.match(r"^/?laba(?![\w])", typed, re.IGNORECASE):
            await msg.reply_text("Try <code>laba</code>, <code>laba kemarin</code>, <code>laba 28</code>, "
                                 "<code>laba bulan ini</code> or <code>laba 2026-11</code>.", parse_mode=ParseMode.HTML)
            return True
        record = None
        if msg.reply_to_message:
            record = self.sales_store.by_message(msg.chat_id, msg.reply_to_message.message_id)
        if is_sale_text(typed):
            await self._new_sale(msg, user, parse_sale(self.sales_cfg, typed, self._today()))
            return True
        in_mode = self._in_sales_mode(msg.chat_id, user.id)
        if record is None and in_mode:
            record = self.sales_store.latest_pending(msg.chat_id, user.id)
        if record is not None and record.status == "pending":
            sale = record.sale.model_copy(deep=True)
            result = apply_correction(self.sales_cfg, sale, typed, self._today())
            if result is not None:
                changed, relook = result
                sale = await asyncio.to_thread(self._resolve_sale, sale, relook)
                self.sales_store.update(record.id, sale=sale)
                await self._send_sale_card(msg, self.sales_store.get(record.id), "✏️ " + ", ".join(changed))
                return True
            if msg.reply_to_message:
                await msg.reply_text(f"I didn't understand that for sale {record.id}.\n\n{SALES_HELP}",
                                     parse_mode=ParseMode.HTML)
                return True
        if in_mode:
            sale = parse_sale(self.sales_cfg, "jual " + typed, self._today())
            if sale.lines and all(re.search(r"[A-Za-z]", l.text) or l.barcode for l in sale.lines) \
                    and all(l.unit_price is not None for l in sale.lines):
                await self._new_sale(msg, user, sale)
            else:
                await msg.reply_text(f"🧾 Sales mode: send a sale or a receipt photo.\n\n{SALES_HELP}",
                                     parse_mode=ParseMode.HTML, reply_markup=self.SALES_KEYS)
            return True
        return False

    # ---------- photos ----------

    def _photos_are_sale(self, messages: list[Message]) -> bool:
        first = messages[0]
        caption = next((m.caption for m in messages if m.caption), None)
        if caption and _RECEIPT_WORDS.match(caption):
            return True
        return self._in_sales_mode(first.chat_id, first.from_user.id)

    async def _sale_from_photos(self, messages: list[Message]) -> None:
        first = messages[0]
        user = first.from_user
        caption = next((m.caption for m in messages if m.caption), None)
        status = await first.reply_text("Reading the receipt…")
        sale_id = new_sale_id(self._today())
        images, paths = [], []
        for n, m in enumerate(messages, start=1):
            file = await m.photo[-1].get_file()
            data = bytes(await file.download_as_bytearray())
            path = self.photo_dir / f"{sale_id}_{n}.jpg"
            path.write_bytes(data)
            images.append((data, "image/jpeg"))
            paths.append(str(path))
        try:
            read = await asyncio.to_thread(self.vision.read_receipt, images, caption)
        except Exception as err:  # VisionError or the API being down
            log.warning("Receipt not read: %s", err)
            await status.delete()
            await first.reply_text(f"⚠️ Couldn't read the receipt ({err}). Type the sale instead.\n\n{SALES_HELP}",
                                   parse_mode=ParseMode.HTML)
            return
        await status.delete()
        if not read.is_receipt:
            await first.reply_text("That doesn't look like a sales receipt. Send the receipt, or type the sale.")
            return
        sale = from_receipt(self.sales_cfg, read, self._today(), sale_id)
        sale.photos = paths
        if caption:  # "jual shopee id reseller": the caption adds sale-level details
            extra = parse_sale(self.sales_cfg, caption if is_sale_text(caption) else "jual " + caption,
                               self._today())
            if extra.channel != self.sales_cfg.default_channel:
                sale.channel = extra.channel
            if extra.category != self.sales_cfg.default_category:
                sale.category = extra.category
            if not extra.payments[0].default:
                sale.payments = extra.payments
            if extra.customer:
                sale.customer, sale.phone = extra.customer, extra.phone or sale.phone
        await self._new_sale(first, user, sale)

    # ---------- building a sale ----------

    def _intake_costs(self) -> dict[str, float]:
        """SKU -> HBB on the bot's latest intake row for it."""
        out: dict[str, tuple[str, float]] = {}
        for r in self.sheet._history():
            sku = str(r.get("preview_sku") or "").upper()
            try:
                cost = float(r.get("cost_price"))
            except (TypeError, ValueError):
                continue
            day = str(r.get("receipt_date") or "")
            if sku and (sku not in out or day >= out[sku][0]):
                out[sku] = (day, cost)
        return {k: v for k, (_, v) in out.items()}

    def _resolve_sale(self, sale: Sale, only: set[int] | None = None) -> Sale:
        """Match products (all lines, or the 1-based `only`) and fill costs. Blocking."""
        by_prefix = by_barcode = None
        unreachable = False
        if self.master:
            def guard(fn):
                def call(arg):
                    nonlocal unreachable
                    try:
                        return fn(arg)
                    except MasterUnavailable as err:
                        log.warning("Sales lookup: %s", err)
                        unreachable = True
                        return []
                return call
            by_prefix, by_barcode = guard(self.master.by_prefix), guard(self.master.by_barcode)
        for n, line in enumerate(sale.lines, start=1):
            if (only is None and not line.verified and not line.options) or (only and n in only):
                sale.lines[n - 1] = resolve_line(self.catalog, line, by_prefix, by_barcode)
        try:
            intake = self._intake_costs()
        except Exception:
            log.exception("Sales: intake history not readable")
            intake = {}
        sale.lines = [fill_cost(self.catalog, l, intake.get((l.sku or "").upper())) for l in sale.lines]
        if unreachable and "accounting not reachable" not in sale.notes:
            sale.notes = "; ".join(x for x in (sale.notes, "accounting not reachable: products not verified") if x)
        return sale

    async def _new_sale(self, message: Message, user, sale: Sale) -> None:
        sale = await asyncio.to_thread(self._resolve_sale, sale)
        record = self.sales_store.create(message.chat_id, user.id, user.full_name, sale)
        await self._send_sale_card(message, record)

    # ---------- the card ----------

    def _sale_card(self, record: SaleRecord, duplicate: list[dict] | None = None) -> tuple[str, InlineKeyboardMarkup]:
        s = record.sale
        when = datetime.fromisoformat(s.sold_on).strftime("%a %d %b %Y") + (f" {s.sold_at}" if s.sold_at else "")
        out = [f"🧾 <b>Sale {e(s.id)}</b> · {e(when)}"]
        if s.sold_on != self._today().isoformat():
            out[0] += " ⚠️ not today"
        bits = [s.channel, s.category]
        if s.customer:
            bits.append(f"{s.customer}{' ' + s.phone if s.phone else ''}")
        if s.cashier:
            bits.append(f"cashier {s.cashier}")
        out.append(" · ".join(e(b) for b in bits))
        if s.receipt_no:
            out.append(f"Receipt <code>{e(s.receipt_no)}</code>")
        out.append("")
        buttons: list[list[InlineKeyboardButton]] = []
        for n, l in enumerate(s.lines, start=1):
            out.append(f"<b>{n}.</b> {e(l.name or l.text)}")
            if l.options:
                out.append("    ❔ Which one? Pick below.")
                for k, sku in enumerate(l.options):
                    buttons.append([InlineKeyboardButton(f"{n}: {sku}", callback_data=f"sl:pick:{s.id}:{n}:{k}")])
            elif l.sku:
                check = "" if l.verified else " (not verified)"
                stock = ""
                if isinstance(l.stock, (int, float)):
                    stock = f" · stock {l.stock:g}" + (" ⚠️" if l.stock < l.qty else "")
                out.append(f"    🔖 <code>{e(l.sku)}</code>{check}{stock}")
            else:
                out.append("    ❌ product not recognised")
            price = f"{l.qty} × {_rp(l.unit_price)}" if l.unit_price is not None else f"{l.qty} × ❌ price?"
            cost = (f"cost {_rp(l.cost)} ({e(l.cost_source)})" if l.cost is not None
                    else "cost unknown (not in profit)")
            out.append(f"    {price} · {cost}")
            gp = l.gp_per_pc
            if gp is not None:
                pct = f" ({100 * gp / l.unit_price:.1f}%)" if l.unit_price else ""
                mark = " ⚠️ below cost" if gp < 0 else ""
                out.append(f"    📈 GP <b>{_rp(gp)}</b>/pc{pct}{' × ' + str(l.qty) if l.qty > 1 else ''}{mark}")
            if l.note:
                out.append(f"    ℹ️ {e(l.note)}")
        t = totals(to_rows(s, "", ""))
        out.append("")
        out.append(f"Total <b>{_rp(s.total)}</b> · GP <b>{_rp(t.gross_profit)}</b>"
                   + (f" ({t.margin:.1f}%)" if t.margin is not None else "")
                   + (f" · {t.pcs_no_cost} pc without cost" if t.pcs_no_cost else ""))
        pay = " + ".join(f"{p.method} {_rp(p.amount)}" + (" (default)" if p.default else "") for p in s.payments)
        out.append(f"💳 {e(pay)}")
        if s.receipt_total and abs(s.receipt_total - s.total) > 0.5:
            out.append(f"⚠️ Receipt total {_rp(s.receipt_total)} ≠ items {_rp(s.total)}.")
        if s.notes:
            out.append(f"📝 {e(s.notes)}")
        if duplicate:
            other = duplicate[0]
            out.append(f"⚠️ Receipt {e(s.receipt_no)} is already in the sheet (sale {e(str(other.get('sale_id')))}, "
                       f"{e(str(other.get('sold_on')))}).")
        problems = s.problems()
        if problems:
            out.append("")
            out += [f"❗ {e(p)}" for p in problems]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data=f"sl:cancel:{s.id}")])
        else:
            buttons.append([InlineKeyboardButton("✅ Save", callback_data=f"sl:save:{s.id}"),
                            InlineKeyboardButton("❌ Cancel", callback_data=f"sl:cancel:{s.id}")])
        out.append("")
        out.append("Reply to fix: <code>1 900.000</code> · <code>1 x2</code> · <code>1 cost 450.000</code> · "
                   "<code>qris</code> · <code>tgl 28</code>")
        return "\n".join(out), InlineKeyboardMarkup(buttons)

    async def _send_sale_card(self, message: Message, record: SaleRecord, header: str | None = None) -> None:
        dup = None
        if record.sale.receipt_no:
            try:
                dup = [r for r in await asyncio.to_thread(self.sales_book().find_receipt, record.sale.receipt_no)
                       if str(r.get("sale_id")) != record.id]
            except Exception:
                log.exception("Receipt duplicate check failed")
        text, keys = self._sale_card(record, dup)
        if header:
            text = f"{e(header)}\n\n{text}"
        sent = await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keys)
        self.sales_store.update(record.id, message_id=sent.message_id)

    # ---------- buttons ----------

    async def _sale_button(self, query, user) -> None:
        parts = query.data.split(":")
        action, sale_id = parts[1], parts[2]
        record = self.sales_store.get(sale_id)
        if record is None:
            await query.answer("Unknown sale.")
            return
        if action == "rv":
            await self._sale_revoke(query, record)
            return
        if action == "rvkeep":
            await query.answer()
            await query.edit_message_reply_markup(None)
            await query.message.reply_text(f"OK, sale {sale_id} kept.")
            return
        if record.status != "pending":
            await query.answer("Already handled.")
            return
        if action == "cancel":
            self.sales_store.update(sale_id, status="cancelled")
            await query.answer("Cancelled.")
            await query.edit_message_reply_markup(None)
            await query.message.reply_text(f"❌ Sale {sale_id} cancelled — nothing written.")
            return
        if action == "pick":
            n, k = int(parts[3]), int(parts[4])
            sale = record.sale.model_copy(deep=True)
            line = sale.lines[n - 1]
            if k >= len(line.options):
                await query.answer("Already picked.")
                return
            sku = line.options[k]
            await query.answer(sku)
            line.text, line.options, line.barcode = sku, [], None
            sale = await asyncio.to_thread(self._resolve_sale, sale, {n})
            self.sales_store.update(sale_id, sale=sale)
            await query.edit_message_reply_markup(None)
            await self._send_sale_card(query.message, self.sales_store.get(sale_id))
            return
        if action in ("save", "dup"):
            await self._save_sale(query, record, force=action == "dup")

    async def _save_sale(self, query, record: SaleRecord, force: bool) -> None:
        sale = record.sale
        if sale.problems():
            await query.answer("Still has problems — see the list.", show_alert=True)
            return
        await query.answer()
        book = self.sales_book()
        if sale.receipt_no and not force:
            try:
                dup = [r for r in await asyncio.to_thread(book.find_receipt, sale.receipt_no)
                       if str(r.get("sale_id")) != sale.id]
            except Exception:
                dup = []
            if dup:
                await query.message.reply_text(
                    f"⚠️ Receipt {sale.receipt_no} is already in the sheet (sale {dup[0].get('sale_id')}). "
                    "Save it again anyway?", reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("Save anyway", callback_data=f"sl:dup:{sale.id}"),
                        InlineKeyboardButton("❌ Cancel", callback_data=f"sl:cancel:{sale.id}")]]))
                return
        rows = to_rows(sale, f"{record.user_name} ({record.user_id})",
                       datetime.now(timezone.utc).isoformat(timespec="seconds"))
        try:
            tab = await asyncio.to_thread(book.append, rows)
        except Exception as err:
            log.exception("Writing sale %s failed", sale.id)
            await query.message.reply_text(f"⚠️ Couldn't write to the sheet ({type(err).__name__}). "
                                           "Nothing saved: tap ✅ Save again in a moment.")
            return
        self.sales_store.update(sale.id, status="saved", tab=tab)
        await query.edit_message_reply_markup(None)
        try:
            await asyncio.to_thread(book.refresh_profit)
        except Exception:
            log.exception("Profit tab refresh failed")
        t = totals(rows)
        url = book.tab_url(sale.sold_on[:7]) or ""
        link = f'<a href="{e(url, quote=True)}">{e(tab)}</a>' if url else e(tab)
        await query.message.reply_text(
            f"✅ Sale <code>{e(sale.id)}</code> saved to {link}: {t.pcs} pcs, {_rp(t.revenue)}, "
            f"GP <b>{_rp(t.gross_profit)}</b>" + (f" ({t.margin:.1f}%)" if t.margin is not None else "")
            + (f", {t.pcs_no_cost} pc without cost" if t.pcs_no_cost else "")
            + f".\nUndo: <code>revoke {e(sale.id)}</code>", parse_mode=ParseMode.HTML)

    # ---------- revoke ----------

    async def _sale_revoke_request(self, msg: Message, sale_id: str) -> None:
        record = self.sales_store.get(sale_id)
        if not record or record.status != "saved":
            await msg.reply_text(f"No saved sale {sale_id}." + (" It isn't saved yet: use its ❌ Cancel."
                                                                 if record and record.status == "pending" else ""))
            return
        t = totals(to_rows(record.sale, "", ""))
        await msg.reply_text(
            f"Remove sale {sale_id} ({record.sale.sold_on}, {t.pcs} pcs, {_rp(t.revenue)}) from {record.tab}?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🗑 Remove it", callback_data=f"sl:rv:{sale_id}"),
                InlineKeyboardButton("Keep", callback_data=f"sl:rvkeep:{sale_id}")]]))

    async def _sale_revoke(self, query, record: SaleRecord) -> None:
        await query.answer()
        await query.edit_message_reply_markup(None)
        if record.status != "saved":
            await query.message.reply_text(f"Sale {record.id} isn't in the sheet.")
            return
        book = self.sales_book()
        try:
            removed = await asyncio.to_thread(book.delete_sale, record.id)
        except Exception as err:
            log.exception("Revoking sale %s failed", record.id)
            await query.message.reply_text(f"⚠️ Couldn't change the sheet ({type(err).__name__}). Try again.")
            return
        self.sales_store.update(record.id, status="revoked")
        try:
            await asyncio.to_thread(book.refresh_profit)
        except Exception:
            log.exception("Profit tab refresh failed")
        await query.message.reply_text(f"🗑 Sale {record.id} removed ({removed} row(s)). Profit updated.")

    # ---------- laba ----------

    async def _profit(self, message: Message, kind: str, value: str) -> None:
        book = self.sales_book()
        try:
            rows = await asyncio.to_thread(book.rows, value[:7])
        except Exception as err:
            log.exception("Reading sales failed")
            await message.reply_text(f"⚠️ Couldn't read the sales tab ({type(err).__name__}).")
            return
        if kind == "day":
            rows = [r for r in rows if str(r.get("sold_on")) == value]
            label = datetime.fromisoformat(value).strftime("%a %d %b %Y")
        else:
            label = datetime.strptime(value, "%Y-%m").strftime("%B %Y")
        t = totals(rows)
        out = [f"📊 <b>Laba {e(label)}</b>"]
        if not rows:
            out.append("No sales recorded.")
            await message.reply_text("\n".join(out), parse_mode=ParseMode.HTML)
            return
        out += _totals_lines(t)
        if kind == "day":
            out.append("")
            for r in rows[:30]:
                gp = r.get("gp_per_pc")
                gp_text = f"GP {_rp(float(gp))}/pc" if gp not in ("", None) else "cost unknown"
                out.append(f"• <code>{e(str(r.get('sku') or r.get('product_name')))}</code> ×{r.get('qty')} @ "
                           f"{_rp(float(r.get('unit_price') or 0))} → {gp_text}")
        else:
            by_day: dict[str, list] = {}
            for r in rows:
                by_day.setdefault(str(r.get("sold_on")), []).append(r)
            out.append("")
            for d in sorted(by_day):
                dt = totals(by_day[d])
                out.append(f"{d[8:]}: {dt.pcs} pcs · {_rp(dt.revenue)} · GP {_rp(dt.gross_profit)}")
        by_channel: dict[str, list] = {}
        for r in rows:
            by_channel.setdefault(str(r.get("channel") or "?"), []).append(r)
        if len(by_channel) > 1:
            out.append("")
            out += [f"{e(c)}: {totals(rs).pcs} pcs · GP {_rp(totals(rs).gross_profit)}"
                    for c, rs in sorted(by_channel.items())]
        await message.reply_text("\n".join(out), parse_mode=ParseMode.HTML)


def _totals_lines(t: Totals) -> list[str]:
    costed = t.pcs - t.pcs_no_cost
    out = [f"{t.sales} sale(s) · <b>{t.pcs}</b> pcs",
           f"💰 Revenue {_rp(t.revenue)}",
           f"🧾 Cost {_rp(t.cost)}",
           f"📈 Gross profit <b>{_rp(t.gross_profit)}</b>"
           + (f" ({t.margin:.1f}%)" if t.margin is not None else "")
           + (f" · {_rp(t.gross_profit / costed)}/pc" if costed else "")]
    if t.pcs_no_cost:
        out.append(f"⚠️ {t.pcs_no_cost} pc(s) without a cost: left out of cost and profit.")
    if t.estimated_pcs:
        out.append(f"ℹ️ {t.estimated_pcs} pc(s) costed from the tag cipher (estimate, ±Rp1,000).")
    return out
