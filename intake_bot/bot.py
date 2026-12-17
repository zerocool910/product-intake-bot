"""Telegram bot: photo -> proposal -> confirm/correct -> sheet row.

Long-polling (Application.run_polling), so it needs no public URL — run it
as a service on any always-on machine.
"""

from __future__ import annotations

import asyncio
import re
import html
import logging
from datetime import datetime, timezone

from zoneinfo import ZoneInfo

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup,
                      ReplyKeyboardRemove, Update)
from telegram.constants import ParseMode
from telegram.error import TimedOut
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

from .barcode import (choose as choose_barcode, from_text as barcode_from_text, gtin_ok, looks_mistyped,
                      scan as scan_barcodes, take_rec)
from .caption import apply_sale_price, parse_caption
from .catalog import Catalog
from . import extras
from .config import Settings, update_env
from .item import DEFAULT_QUANTITY, ItemFields, auto_descriptor, review, sample_rows, to_import_row
from .master import MasterUnavailable, ProductMaster, base_reference, match, parse_descriptor
from .naming import decode_cipher
from .lookup import MIN_PREFIX, build_prefix, format_result, matches_gender, parse_lookup
from .session import END_LABEL, RECAP_LABEL, greeting, staged_recap, summary as session_summary
from .sales_bot import SALES_HELP, SalesMixin
from .sheet import Sheet
from .store import Intake, Store
from .structured import FORMAT_HELP, match_to_photo, parse_structured, photo_differences
from .group import (apply_change, apply_rules, count_check, descriptors_within_group, gender_from_codes, gender_from_size, size_check,
                    parse_command, quick_change, split_caption, split_variant_lines)
from .vision import PhotoResult, Vision, VisionError

log = logging.getLogger(__name__)
ALBUM_WAIT_SECONDS = 2.0

MARKS_HELP = (
    "<b>What the marks mean</b> (you don't press them):\n"
    "📦 <b>Restock of existing …</b> — already in accounting; more stock. Tap ✅.\n"
    "🆕 <b>New product …</b> — not in accounting yet; created on import. Tap ✅.\n"
    "❓ next to a field — Claude wasn't sure from the photo. Check it; if wrong, reply e.g. <code>case gold</code>.\n"
    "❔ <b>Which product is this?</b> — tap the right product button (AC/EXP/CA).\n"
    "⚠️ <b>Product master not reachable</b> — couldn't check accounting this time; you can still confirm.\n\n"
    "Undo a saved item or group: <code>revoke 20261125-8a6b15</code> (id from the confirmation).\n"
    "What's staged so far: tap 📋 Recap (or <code>rekap</code>).\n\n"
    "To change something, reply to the summary in plain words. Buttons under the message: "
    "✅ Confirm · ❌ Cancel · 🔁 Replace · ➕ Add qty."
)

HELP = (
    "Send a photo of one item (add the tag/box as extra photos in the same album).\n"
    "Caption: brand, the price number, gender, SKU, and optionally strap/colors in tag order — e.g.\n"
    "<code>Seiko 1.250.000 sku SRPD53K1 G ss silver bd silver 1pcs</code>\n"
    "<code>AC 950k ref 1007 L leather black bd rose gold qty 2</code>\n"
    "• List brands (AC, EXP, Seiko, Casio…): type the distributor <b>list price</b>.\n"
    "• Nett brands (Bonia, Timberland…): type the <b>cost</b>.\n"
    "• SALE brands: type the selling price.\n"
    "Clocks: add <code>JD</code> or <code>clock</code>, e.g. <code>Seiko JD 250k sku QXA756W</code>.\n"
    "<b>Several watches of one model in one photo</b>: one caption for all, with the total as a check, e.g. "
    "<code>Ac 5014 semua warna 2.000.000 5 pcs</code>. Different price per colour: one line each, e.g. "
    "<code>Silver 980.000 L</code> / <code>Full black 1.180.000 G</code>. Fix one by number: "
    "<code>3 dial black</code>, <code>4 1.180.000 G</code>.\n"
    "Then reply to my summary in plain words to fix anything (\"rubber not leather, ladies\"), "
    "and press ✅ when it's right."
)


class IntakeBot(SalesMixin):
    def __init__(self, settings: Settings, catalog: Catalog, store: Store, vision: Vision, sheet: Sheet,
                 master: ProductMaster | None = None):
        self.s, self.catalog, self.store, self.vision, self.sheet = settings, catalog, store, vision, sheet
        self.master = master
        self.photo_dir = settings.data_dir / "photos"
        self.photo_dir.mkdir(parents=True, exist_ok=True)
        self._albums: dict[str, list[Message]] = {}
        self._waiting: dict[tuple[int, int], list[Message]] = {}  # photos sent with no session open
        self._pending_sheet: dict[int, tuple[str, str | None]] = {}  # admin's /sheet fresh|new awaiting a tap
        self.tz = ZoneInfo(getattr(settings, "timezone", "Asia/Jakarta"))
        self._init_sales()

    # ---------- menu and intake sessions ----------

    MENU = InlineKeyboardMarkup([[InlineKeyboardButton("📦 1. Intake", callback_data="menu:intake"),
                                  InlineKeyboardButton("🧾 2. Sales", callback_data="menu:sales"),
                                  InlineKeyboardButton("🧰 3. Other tasks", callback_data="menu:other")]])
    SESSION_KEYS = ReplyKeyboardMarkup([[RECAP_LABEL, END_LABEL]], resize_keyboard=True, is_persistent=True)

    def _other_tasks(self, user) -> str:
        """Every command the bot understands (admin-only ones only for admins)."""
        lines = [
            "🧰 <b>Other tasks</b> — type these any time:",
            "",
            "🔎 <code>cek SRPD53K1</code> / <code>cek AC 5014</code> (/cek) — is it in accounting, its stock, "
            "and what the bot has received. Add L / G to filter AC/EXP/CA models.",
            "🗑 <code>revoke &lt;id&gt;</code> (/revoke, batal) — undo a saved item or a whole group, using the id "
            "from its confirmation (e.g. 20261125-8a6b15, or …-3 for one watch).",
            "🧾 <code>jual SRPD53K1 1.850.000 qris</code> — record a sale any time (or 🧾 Sales in the menu, "
            "then just type sales or send receipt photos).",
            "📊 <code>laba</code> / <code>laba kemarin</code> / <code>laba 28</code> / <code>laba bulan ini</code> "
            "(/laba) — pieces sold, revenue, cost and gross profit.",
            "🗑 <code>revoke S20261201-ab12cd</code> — remove a saved sale.",
            "🗂 /sheet — which spreadsheet the bot writes to, with a link.",
            "❔ <code>?</code> or <code>help</code> — what the marks in a summary mean.",
            "🏠 /start or /menu — this menu.",
            "",
            "<b>During an intake session</b>:",
            f"📋 {RECAP_LABEL} (rekap, /rekap) — what's staged and what's already in the sheet.",
            f"⏹ {END_LABEL} (/end, selesai) — write the staged items to the sheet and get the summary.",
            "✏️ Reply to a summary to correct it; in a group start with the number (<code>3 dial black</code>, "
            "<code>1,3 1.900.000</code>, <code>hapus 5</code>) or <code>semua …</code> for all.",
        ]
        if user.id in getattr(self.s, "admin_user_ids", frozenset()):
            lines += ["", "<b>Admin</b>:",
                      "🔧 <code>/sheet set &lt;ID or link&gt;</code> — switch to another spreadsheet.",
                      "🧹 <code>/sheet fresh [label]</code> — empty month tab now (the old one is renamed and kept).",
                      "🆕 <code>/sheet new [name]</code> — create a new spreadsheet file (needs a Shared Drive "
                      "folder) and switch to it."]
        return "\n".join(lines)

    async def _show_menu(self, message: Message, first_name: str | None) -> None:
        await message.reply_text(greeting(first_name), parse_mode=ParseMode.HTML, reply_markup=self.MENU)

    async def _start_intake(self, message: Message, user) -> None:
        self.sales_store.set_mode(message.chat_id, user.id, None)
        session = self.store.start_session(message.chat_id, user.id, user.full_name)
        started = datetime.fromisoformat(session.started_at).astimezone(self.tz)
        await message.reply_text(
            f"📦 <b>Intake session started</b> ({started:%H:%M}).\n\n{HELP}\n\n"
            f"✅ Confirm only stages an item; everything is written to the sheet when you tap "
            f"<b>{END_LABEL}</b> below (or send /end).",
            parse_mode=ParseMode.HTML, reply_markup=self.SESSION_KEYS)
        waiting = self._waiting.pop((message.chat_id, user.id), None)
        if waiting:
            await self._process(waiting, session.id)

    async def _end_requested(self, message: Message, user) -> None:
        session = self.store.active_session(message.chat_id, user.id)
        if not session:
            await message.reply_text("No intake session is open.", reply_markup=ReplyKeyboardRemove())
            await self._show_menu(message, user.first_name)
            return
        pending = [i for i in self.store.session_items(session.id) if i.status == "pending"]
        if pending:
            listing = "\n".join(f"• <code>{html.escape(i.id)}</code> {html.escape(i.fields.brand or '?')} "
                                 f"{html.escape(i.fields.manufacturer_sku or i.fields.ref_code or '')}"
                                 for i in pending)
            await message.reply_text(
                f"⏳ <b>{len(pending)} item(s) not confirmed yet</b> — they are NOT in the sheet:\n{listing}\n\n"
                "Confirm or cancel them first, or discard them and end.",
                parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📋 Show them", callback_data=f"end:review:{session.id}")],
                    [InlineKeyboardButton("🗑 Discard them & end", callback_data=f"end:discard:{session.id}")],
                    [InlineKeyboardButton("↩️ Keep receiving", callback_data=f"end:keep:{session.id}")]]))
            return
        await self._finish_session(message, session.id, user.first_name)

    async def _finish_session(self, message: Message, session_id: int, first_name: str | None) -> None:
        written, notes, error = await self._commit_session(session_id)
        if error:
            left = sum(1 for i in self.store.session_items(session_id) if i.status == "staged")
            await message.reply_text(
                f"⚠️ Couldn't write to the sheet ({error}). {written} item(s) written, {left} still staged. "
                f"Your session is still open: tap {END_LABEL} again in a moment.", reply_markup=self.SESSION_KEYS)
            return
        session = self.store.end_session(session_id)
        text = session_summary(session, self.store.session_items(session_id), self.tz, self.sheet.tab_title(),
                               self.sheet.tab_url())
        if written:
            text = f"💾 {written} item(s) written to the sheet.\n" + "\n".join(f"ℹ️ {n}" for n in notes) + \
                   ("\n" if notes else "") + "\n" + text
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=ReplyKeyboardRemove())
        await self._show_menu(message, first_name)

    async def remind_staged(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Evening reminder: staged items aren't in the sheet until the session ends."""
        for s in self.store.open_sessions():
            staged = [i for i in self.store.session_items(s.id) if i.status == "staged"]
            if staged:
                pcs = sum(i.saved_qty or 0 for i in staged)
                await context.bot.send_message(
                    s.chat_id, f"⏳ {s.user_name}: {len(staged)} item(s), {pcs} pcs are confirmed but NOT in the "
                               f"sheet yet. Tap {END_LABEL} to write them.", reply_markup=self.SESSION_KEYS)

    async def _menu_or_end_button(self, query, user) -> None:
        kind, _, rest = query.data.partition(":")
        message = query.message
        if kind == "menu":
            await query.answer()
            if rest in ("intake", "intake_use"):
                await query.edit_message_reply_markup(None)
                await self._start_intake(message, user)
            elif rest == "sales":
                await query.edit_message_reply_markup(None)
                await self._start_sales(message, user)
            elif rest == "other":
                await message.reply_text(self._other_tasks(user), parse_mode=ParseMode.HTML,
                                         reply_markup=self.MENU)
            elif rest == "dismiss":
                self._waiting.pop((message.chat_id, user.id), None)
                await query.edit_message_text("OK, photo not used.")
            return
        action, _, sid = rest.partition(":")
        session = self.store.session(int(sid)) if sid.isdigit() else None
        if not session or session.ended_at or session.user_id != user.id:
            await query.answer("This session is already closed.")
            return
        pending = [i for i in self.store.session_items(session.id) if i.status == "pending"]
        await query.answer()
        await query.edit_message_reply_markup(None)
        if action == "review":
            shown_groups = set()
            for i in pending:
                if i.group_id:
                    if i.group_id not in shown_groups:
                        shown_groups.add(i.group_id)
                        await self._send_group_summary(message, i.group_id)
                else:
                    await self._send_summary(message, i)
            await message.reply_text(f"Confirm or cancel each one, then tap {END_LABEL} again.",
                                     reply_markup=self.SESSION_KEYS)
        elif action == "discard":
            for i in pending:
                self.store.update(i.id, status="cancelled")
                if i.group_id:
                    self.store.update_group(i.group_id, status="cancelled")
            await self._finish_session(message, session.id, user.first_name)
        else:
            await message.reply_text("OK, keep sending photos.", reply_markup=self.SESSION_KEYS)

    # ---------- access ----------

    async def _allowed(self, update: Update) -> bool:
        user = update.effective_user
        if user and user.id in self.s.allowed_user_ids:
            return True
        if update.effective_message:
            await update.effective_message.reply_text(
                f"This bot is private. Ask the owner to add your Telegram ID: {user.id if user else '?'}")
        log.warning("Rejected user %s", user.id if user else None)
        return False

    # ---------- handlers ----------

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        msg, user = update.effective_message, update.effective_user
        if self._in_sales_mode(msg.chat_id, user.id):
            await msg.reply_text(f"🧾 Sales mode is on.\n\n{SALES_HELP}\n\nTap <b>⏹ End sales</b> when you're done.",
                                 parse_mode=ParseMode.HTML, reply_markup=self.SALES_KEYS)
        elif self.store.active_session(msg.chat_id, user.id):
            await msg.reply_text(f"📦 Your intake session is still open.\n\n{HELP}\n\n"
                                 f"Tap <b>{END_LABEL}</b> when you're done.",
                                 parse_mode=ParseMode.HTML, reply_markup=self.SESSION_KEYS)
        else:
            await self._show_menu(msg, user.first_name)

    # ---------- colours and strap types ----------

    @property
    def _extras_path(self):
        return self.s.data_dir / extras.FILE_NAME

    async def colors_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await update.effective_message.reply_text(
                extras.listing(self.catalog, "colors") + "\n\nAdd one: <code>/addcolor RHD Rhodium</code>",
                parse_mode=ParseMode.HTML)

    async def straps_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await update.effective_message.reply_text(
                extras.listing(self.catalog, "strap_types") + "\n\nAdd one: <code>/addstrap TI Titanium Mesh</code>",
                parse_mode=ParseMode.HTML)

    _ADD_NOTE = ("⚠️ Add it in accounting too (Settings → same name, exactly), or rows using it won't import. "
                 "Once accounting has it, tell the developer to put it in config/codes.yaml.")

    async def _add_extra(self, update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str, usage: str) -> None:
        if not await self._allowed(update):
            return
        msg, args = update.effective_message, list(context.args or [])
        if len(args) < 2:
            await msg.reply_text(usage, parse_mode=ParseMode.HTML)
            return
        number = args.pop() if kind == "colors" and len(args) > 2 and re.fullmatch(r"\d{2}", args[-1]) else None
        try:
            row = extras.add(self.catalog, self._extras_path, kind, args[0], " ".join(args[1:]), number)
        except extras.ExtraError as e:
            await msg.reply_text(f"❌ {html.escape(str(e))}", parse_mode=ParseMode.HTML)
            return
        extra = f" (colour number {row.number}, used only for the AC/EXP/CA SKU preview)" if row.number else ""
        await msg.reply_text(f"✅ Added <code>{row.code}</code> — {html.escape(row.name)}{extra}.\n\n{self._ADD_NOTE}",
                             parse_mode=ParseMode.HTML)

    async def addcolor_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._add_extra(update, context, "colors",
                              "Add a colour: <code>/addcolor CODE Name [number]</code>, e.g. "
                              "<code>/addcolor RHD Rhodium</code>. Code = 3 letters. See them with /colors.")

    async def addstrap_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._add_extra(update, context, "strap_types",
                              "Add a strap type / material: <code>/addstrap CODE Name</code>, e.g. "
                              "<code>/addstrap TI Titanium Mesh</code>. Code = 2 letters. See them with /straps.")

    async def _remove_extra(self, update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
        if not await self._allowed(update):
            return
        msg, key = update.effective_message, " ".join(context.args or [])
        if not key:
            await msg.reply_text("Type the code or name, e.g. <code>/delcolor RHD</code>. Only ones added in the bot "
                                 "(➕) can be removed.", parse_mode=ParseMode.HTML)
            return
        try:
            row = extras.remove(self.catalog, self._extras_path, kind, key)
        except extras.ExtraError as e:
            await msg.reply_text(f"❌ {html.escape(str(e))}", parse_mode=ParseMode.HTML)
            return
        await msg.reply_text(f"🗑 Removed <code>{row.code}</code> — {html.escape(row.name)}.", parse_mode=ParseMode.HTML)

    async def delcolor_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._remove_extra(update, context, "colors")

    async def delstrap_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._remove_extra(update, context, "strap_types")

    async def lookup_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._lookup(update.effective_message, " ".join(context.args or []))

    async def _lookup(self, msg: Message, query: str) -> None:
        """Read-only: is this reference in accounting, with what stock, and what
        has the bot received for it."""
        if not query:
            await msg.reply_text("Type the SKU or model after cek, e.g. <code>cek SRPD53K1</code> or "
                                 "<code>cek AC 5014</code>.", parse_mode=ParseMode.HTML)
            return
        code, rest = barcode_from_text(query)
        digits = re.sub(r"[\s\-]", "", query)
        if not code and digits.isdigit() and gtin_ok(digits):
            code, rest = digits, ""
        if code and not rest.strip():
            await self._lookup_barcode(msg, code)
            return
        prefix, label, gender = build_prefix(self.catalog, query)
        if gender:
            label += f" ({gender})"
        if len(prefix) < MIN_PREFIX:
            await msg.reply_text(f"Type at least {MIN_PREFIX} characters of the code.")
            return
        products = None
        if self.master:
            try:
                products = await asyncio.to_thread(self.master.by_prefix, prefix)
                products = [p for p in products if matches_gender(prefix, p.sku, gender)]
            except MasterUnavailable as err:
                log.warning("Lookup: %s", err)
        try:
            rows = await asyncio.to_thread(self.sheet._history)
            receipts = [r for r in rows if str(r.get("preview_sku", "")).upper().startswith(prefix)
                        and matches_gender(prefix, str(r.get("preview_sku", "")), gender)]
        except Exception:
            log.exception("Lookup: sheet history failed")
            receipts = None
        await msg.reply_text(format_result(label, prefix, products, receipts), parse_mode=ParseMode.HTML)

    async def _lookup_barcode(self, msg: Message, code: str) -> None:
        products = None
        if self.master:
            try:
                products = await asyncio.to_thread(self.master.by_barcode, code)
            except MasterUnavailable as err:
                log.warning("Lookup: %s", err)
        try:
            rows = await asyncio.to_thread(self.sheet._history)
            receipts = [r for r in rows if str(r.get("barcode", "")).upper() == code]
        except Exception:
            log.exception("Lookup: sheet history failed")
            receipts = None
        await msg.reply_text(format_result(f"Barcode {code}", "", products, receipts), parse_mode=ParseMode.HTML)

    async def sales_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._start_sales(update.effective_message, update.effective_user)

    async def laba_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            text = "laba " + " ".join(context.args or [])
            await self._sale_text(update.effective_message, update.effective_user, text.strip())

    async def end_sales_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._end_sales(update.effective_message, update.effective_user)

    async def revoke_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            if not context.args:
                await update.effective_message.reply_text("Send the id after revoke, e.g. /revoke 20261125-8a6b15")
                return
            await self._revoke_request(update.effective_message, context.args[0].lower())

    async def recap_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._recap(update.effective_message, update.effective_user)

    async def _recap(self, msg: Message, user) -> None:
        session = self.store.active_session(msg.chat_id, user.id)
        if not session:
            await msg.reply_text("No intake session is open, so nothing is staged.")
            return
        await msg.reply_text(staged_recap(session, self.store.session_items(session.id), self.tz),
                             parse_mode=ParseMode.HTML, reply_markup=self.SESSION_KEYS)

    # ---------- spreadsheet settings ----------

    _SHEET_ID = re.compile(r"(?:/spreadsheets/d/)?([A-Za-z0-9_-]{25,})")

    def _service_email(self) -> str:
        try:
            import json
            with open(self.s.google_credentials_file, encoding="utf-8") as fh:
                return json.load(fh).get("client_email", "?")
        except Exception:
            return "?"

    def _probe_sheet(self, sheet_id: str) -> str:
        """Title of the spreadsheet, opened read-only; raises if the bot can't open it."""
        import gspread
        return gspread.service_account(filename=self.s.google_credentials_file).open_by_key(sheet_id).title

    def _open_sheet(self, sheet_id: str) -> Sheet:
        return Sheet(self.s.google_credentials_file, sheet_id, self.s.worksheet, self.s.timezone)

    async def sheet_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        msg, user, args = update.effective_message, update.effective_user, list(context.args or [])
        e = html.escape
        if not args:
            title = await asyncio.to_thread(lambda: self.sheet.book.title)
            url = self.sheet.tab_url() or ""
            await msg.reply_text(
                f"🗂 <b>Spreadsheet</b>: {e(title)}\nID <code>{e(self.sheet.book.id)}</code>\n"
                f"Tab now: <a href=\"{e(url, quote=True)}\">{e(self.sheet.tab_title())}</a>\n"
                f"Bot's Google account (share new sheets with it as Editor): <code>{e(self._service_email())}</code>\n\n"
                "Admins: <code>/sheet set &lt;ID or link&gt;</code> · <code>/sheet fresh</code> (empty month tab now) · "
                "<code>/sheet new [name]</code> (new file)", parse_mode=ParseMode.HTML)
            return
        sub_cmd = args[0].lower()
        if sub_cmd not in ("set", "fresh", "new") or (sub_cmd == "set" and len(args) < 2):
            await msg.reply_text("Use /sheet, /sheet set <ID or link>, /sheet fresh [label] or /sheet new [name].")
            return
        if user.id not in getattr(self.s, "admin_user_ids", frozenset()):
            await msg.reply_text("Only an admin can change the spreadsheet (ADMIN_USER_IDS in the bot's .env).")
            return
        if sub_cmd == "fresh":
            label = " ".join(args[1:]) or None
            self._pending_sheet[user.id] = ("fresh", label)
            await msg.reply_text(
                f"Start an <b>empty {e(self.sheet.tab_title())}</b> tab now?\nThe current one is renamed to "
                f"<b>{e(label or self.sheet.tab_title() + ' (old …)')}</b> and kept as is. The bot's same-day and "
                "duplicate checks won't see its rows anymore. Rows in it that weren't imported yet must be imported "
                "from that tab.", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🧹 Start fresh tab", callback_data="sh:fresh:-"),
                    InlineKeyboardButton("Keep", callback_data="sh:keep:-")]]))
            return
        if sub_cmd == "new":
            folder = getattr(self.s, "sheet_folder_id", "")
            if not folder:
                await msg.reply_text(
                    "I can't create files myself: my Google service account has no storage of its own. Either:\n"
                    f"1. create a spreadsheet yourself, share it with <code>{e(self._service_email())}</code> as "
                    "Editor, then <code>/sheet set &lt;link&gt;</code>; or\n"
                    "2. give me a Shared Drive folder (SHEET_FOLDER_ID in .env, me as Content manager) and I'll "
                    "create files there.", parse_mode=ParseMode.HTML)
                return
            name = " ".join(args[1:]) or f"Product intake {self.sheet.today():%Y}"
            self._pending_sheet[user.id] = ("new", name)
            await msg.reply_text(
                f"Create a new spreadsheet <b>{e(name)}</b> in the Shared Drive folder and switch to it?",
                parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🆕 Create & switch", callback_data="sh:new:-"),
                    InlineKeyboardButton("Keep", callback_data="sh:keep:-")]]))
            return
        m = self._SHEET_ID.search(args[1])
        if not m:
            await msg.reply_text("That doesn't look like a Google Sheets ID or link.")
            return
        new_id = m.group(1)
        if new_id == self.sheet.book.id:
            await msg.reply_text("That's already the spreadsheet in use.")
            return
        try:
            title = await asyncio.to_thread(self._probe_sheet, new_id)
        except Exception as err:
            log.warning("Probe of sheet %s failed: %s", new_id, err)
            await msg.reply_text(
                f"❌ I can't open that spreadsheet ({e(type(err).__name__)}). Share it with "
                f"<code>{e(self._service_email())}</code> as <b>Editor</b>, then try again.", parse_mode=ParseMode.HTML)
            return
        await msg.reply_text(
            f"Switch the bot to <b>{e(title)}</b>?\nID <code>{e(new_id)}</code>\n\n"
            f"New receipts go to its <b>{e(self.sheet.tab_title())}</b> tab (created if missing). Rows already in the "
            "old spreadsheet stay there, and same-day / duplicate checks will only see the new one.",
            parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Switch", callback_data=f"sh:set:{new_id}"),
                InlineKeyboardButton("Keep", callback_data="sh:keep:-")]]))

    async def _sheet_button(self, query, user) -> None:
        _, action, new_id = query.data.split(":", 2)
        await query.answer()
        await query.edit_message_reply_markup(None)
        if action not in ("set", "fresh", "new"):
            self._pending_sheet.pop(user.id, None)
            await query.message.reply_text("OK, spreadsheet unchanged.")
            return
        if user.id not in getattr(self.s, "admin_user_ids", frozenset()):
            await query.message.reply_text("Only an admin can change the spreadsheet.")
            return
        staged = [(s, n) for s in self.store.open_sessions()
                  if (n := sum(1 for i in self.store.session_items(s.id) if i.status == "staged"))]
        if staged:
            who = ", ".join(f"{s.user_name} ({n})" for s, n in staged)
            await query.message.reply_text(
                f"⏳ Not changed: items are staged in open sessions ({who}). End those sessions first so their "
                "receipts don't end up split across two tabs or files, then try again.")
            return
        pending = self._pending_sheet.pop(user.id, None)
        if action == "fresh":
            label = pending[1] if pending and pending[0] == "fresh" else None
            try:
                old_name, new_name = await asyncio.to_thread(self.sheet.fresh_tab, label)
            except Exception as err:
                log.exception("Fresh tab failed")
                await query.message.reply_text(f"❌ Couldn't start a fresh tab ({type(err).__name__}).")
                return
            log.info("User %s started a fresh tab: %r -> %r", user.id, old_name, new_name)
            url = self.sheet.tab_url() or ""
            await query.message.reply_text(
                f"🧹 Fresh tab <a href=\"{html.escape(url, quote=True)}\">{html.escape(new_name)}</a> started. "
                f"The previous rows are in <b>{html.escape(old_name)}</b>.", parse_mode=ParseMode.HTML)
            return
        if action == "new":
            name = pending[1] if pending and pending[0] == "new" else f"Product intake {self.sheet.today():%Y}"
            try:
                new_id = await asyncio.to_thread(self._create_sheet, name)
            except Exception as err:
                log.exception("Creating a spreadsheet failed")
                await query.message.reply_text(
                    f"❌ Couldn't create the file ({type(err).__name__}). Check SHEET_FOLDER_ID is a Shared Drive "
                    "folder where my service account is Content manager, or create the file yourself and use "
                    "/sheet set <link>.")
                return
        await self._switch_to(query.message, user, new_id)

    def _create_sheet(self, name: str) -> str:
        import gspread
        client = gspread.service_account(filename=self.s.google_credentials_file)
        return client.create(name, folder_id=self.s.sheet_folder_id).id

    async def _switch_to(self, query_message: Message, user, new_id: str) -> None:
        """Open, prepare and switch to spreadsheet `new_id` (used by /sheet set and /sheet new)."""
        try:
            new_sheet = await asyncio.to_thread(self._open_sheet, new_id)
            await asyncio.to_thread(new_sheet.write_guide, sample_rows(self.catalog))
        except Exception as err:
            log.exception("Switching to sheet %s failed", new_id)
            await query_message.reply_text(f"❌ Couldn't set up the new spreadsheet ({type(err).__name__}). "
                                           "Still using the old one.")
            return
        old_id = self.sheet.book.id
        self.sheet = new_sheet
        try:
            update_env("SHEET_ID", new_id)
            saved = "Saved in .env, so it stays after a restart."
        except Exception:
            log.exception("Couldn't update .env")
            saved = "⚠️ Couldn't update .env: after a restart the bot will use the old one. Update SHEET_ID by hand."
        log.info("User %s switched the spreadsheet %s -> %s", user.id, old_id, new_id)
        url = new_sheet.tab_url() or ""
        await query_message.reply_text(
            f"✅ Now using <a href=\"{html.escape(url, quote=True)}\">{html.escape(new_sheet.book.title)}</a>. {saved}",
            parse_mode=ParseMode.HTML)

    async def end_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._end_requested(update.effective_message, update.effective_user)

    async def photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        msg = update.effective_message
        if msg.media_group_id:
            # Albums arrive as one update per photo; collect them, then process once.
            group = self._albums.setdefault(msg.media_group_id, [])
            group.append(msg)
            if len(group) == 1:
                context.job_queue.run_once(self._album_ready, ALBUM_WAIT_SECONDS,
                                           data=msg.media_group_id, name=f"album-{msg.media_group_id}")
            return
        await self._photos_in(([msg]))

    async def _album_ready(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        messages = self._albums.pop(context.job.data, [])
        if messages:
            await self._photos_in(messages)

    async def _photos_in(self, messages: list[Message]) -> None:
        first = messages[0]
        if self._photos_are_sale(messages):
            await self._sale_from_photos(messages)
            return
        session = self.store.active_session(first.chat_id, first.from_user.id)
        if session:
            await self._process(messages, session.id)
            return
        self._waiting[(first.chat_id, first.from_user.id)] = messages
        await first.reply_text(
            "No intake session is open. Start one and use this photo?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📦 Start intake & use it", callback_data="menu:intake_use"),
                InlineKeyboardButton("Not now", callback_data="menu:dismiss")]]))

    async def _process(self, messages: list[Message], session_id: int | None = None) -> None:
        first = messages[0]
        user = first.from_user
        caption = next((m.caption for m in messages if m.caption), None)
        rec, caption = take_rec(caption)     # "(rec barcode)": record the barcode(s) from the photos
        structured = parse_structured(self.catalog, caption)
        if structured and structured.problems:
            await first.reply_text("❗ <b>Caption not accepted</b>, nothing was read:\n"
                                   + "\n".join(f"• {html.escape(p)}" for p in structured.problems)
                                   + "\n\n" + FORMAT_HELP + "\nFix the caption and send the photo again.",
                                   parse_mode=ParseMode.HTML)
            return
        intake_id = self.store.new_id()
        status = await first.reply_text("Looking at the photo…" + (" (reading the barcode too)" if rec else ""))

        # Save the largest size of each photo durably (Telegram file URLs expire).
        images, paths = [], []
        for n, m in enumerate(messages, start=1):
            file = await m.photo[-1].get_file()
            data = bytes(await file.download_as_bytearray())
            path = self.photo_dir / f"{intake_id}_{n}.jpg"
            path.write_bytes(data)
            images.append((data, "image/jpeg"))
            paths.append(str(path))

        try:
            result = await asyncio.to_thread(self.vision.propose_items, images, caption)
        except VisionError as e:
            result = PhotoResult(count=1, count_sure=True, items=[ItemFields(notes=f"Photo not read: {e}")], notes="")
        scanned = await asyncio.to_thread(scan_barcodes, [d for d, _ in images], rec)

        if structured or len(result.items) > 1:
            await status.delete()
            await self._start_group(first, user, session_id, intake_id, result, caption, paths, scanned, rec,
                                    structured)
            return
        proposed = self._with_barcode(result.items[0], scanned)
        if rec and not proposed.barcode and not scanned:
            proposed = proposed.model_copy(update={"notes": f"{proposed.notes or ''} [barcode: none found in the "
                                                            "photo, send a closer photo of the bars or type "
                                                            "\"barcode <digits>\"]".strip()})
        fields = apply_sale_price(self.catalog, proposed.merged(parse_caption(self.catalog, caption)))
        intake = self.store.create(intake_id, first.chat_id, user.id, user.full_name, fields, paths, session_id)
        await status.delete()
        await self._send_summary(first, intake)

    async def text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        msg, user = update.effective_message, update.effective_user
        typed = (msg.text or "").strip()
        if typed == RECAP_LABEL or typed.lower() in ("rekap", "recap", "staged", "/rekap", "/recap", "/staged"):
            await self._recap(msg, user)
            return
        if typed == END_LABEL or typed.lower() in ("/end", "end intake", "selesai"):
            await self._end_requested(msg, user)
            return
        if m := re.match(r"^/?(?:revoke|batal|cabut|undo)\s+(s\d{8}-[0-9a-f]{6})$", typed, re.I):
            await self._sale_revoke_request(msg, "S" + m.group(1)[1:].lower())
            return
        if m := re.match(r"^/?(?:revoke|batal|cabut|undo)\s+(\d{8}-[0-9a-f]{6}(?:-\d{1,2})?)$", typed, re.I):
            await self._revoke_request(msg, m.group(1).lower())
            return
        query = parse_lookup(typed)
        if query is not None:
            await self._lookup(msg, query)
            return
        if not any(ch.isalnum() for ch in typed) or typed.lower() in ("help", "bantuan", "?", "apa", "how"):
            # "?", "??", "👍", "help": explain, never send to Claude as an edit.
            await msg.reply_text(MARKS_HELP, parse_mode=ParseMode.HTML)
            return
        session = self.store.active_session(msg.chat_id, user.id)
        if not session and typed.lower() in ("1", "intake", "1. intake"):
            await self._start_intake(msg, user)
            return
        if not session and typed.lower() in ("2", "sales", "jual", "2. sales"):
            await self._start_sales(msg, user)
            return
        if not session and typed.lower() in ("3", "other", "other tasks"):
            await msg.reply_text(self._other_tasks(user), parse_mode=ParseMode.HTML, reply_markup=self.MENU)
            return
        if await self._sale_text(msg, user, typed):
            return
        group = None
        if msg.reply_to_message:
            group = self.store.group_by_message(msg.chat_id, msg.reply_to_message.message_id)
        if not group:
            pending_group = self.store.latest_pending_group(msg.chat_id, user.id)
            if pending_group and (parse_command(typed) or not self.store.latest_pending(msg.chat_id, user.id)):
                group = pending_group
        if group and group.status == "pending":
            await self._group_text(msg, group.id, typed)
            return
        intake = None
        if msg.reply_to_message:
            intake = self.store.by_message(msg.chat_id, msg.reply_to_message.message_id)
        intake = intake or self.store.latest_pending(msg.chat_id, msg.from_user.id)
        if not intake or intake.status != "pending":
            if session:
                await msg.reply_text(f"Nothing pending to correct. Send the next photo, or tap {END_LABEL}.",
                                     reply_markup=self.SESSION_KEYS)
            else:
                await self._show_menu(msg, user.first_name)
            return
        code, rest = barcode_from_text(typed)
        base = apply_change(intake.fields, {"barcode": code}) if code else intake.fields
        if code and not any(ch.isalnum() for ch in rest):
            corrected = base
        else:
            try:
                corrected = await asyncio.to_thread(self.vision.correct, base, rest if code else msg.text)
            except VisionError as e:
                await msg.reply_text(f"Couldn't apply that: {e}")
                return
        fields = apply_sale_price(self.catalog, corrected)
        self.store.update(intake.id, fields=fields)
        await self._send_summary(msg, self.store.get(intake.id))

    async def button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not await self._allowed(update):
            await query.answer()
            return
        if query.data.startswith(("menu:", "end:")):
            await self._menu_or_end_button(query, update.effective_user)
            return
        if query.data.startswith("g:"):
            await self._group_button(query)
            return
        if query.data.startswith("sh:"):
            await self._sheet_button(query, update.effective_user)
            return
        if query.data.startswith("sl:"):
            await self._sale_button(query, update.effective_user)
            return
        if query.data.startswith("rv:"):
            await self._revoke_button(query, update.effective_user)
            return
        action, intake_id = query.data.split(":", 1)
        picked = None
        if action == "pick":
            intake_id, picked = intake_id.split(":", 1)
        intake = self.store.get(intake_id)
        if not intake or intake.status != "pending":
            await query.answer("Already handled.")
            return

        if action == "pick":
            await query.answer("Got it.")
            await self._apply_pick(query.message, intake, picked)
            return

        if action == "cancel":
            self.store.update(intake.id, status="cancelled")
            await query.answer("Cancelled.")
            await query.edit_message_reply_markup(None)
            await query.message.reply_text(f"❌ {intake.id} cancelled — nothing written.")
            return

        status, text = await self._save_item(intake, action)
        if status == "invalid":
            await query.answer("Still has problems — see the list.", show_alert=True)
            return
        if status == "conflict":
            await query.answer("Already received today: choose Replace or Add qty.", show_alert=True)
            return
        await query.answer("Saved.")
        await query.edit_message_reply_markup(None)
        await query.message.reply_text(text)

    async def _save_item(self, intake: Intake, action: str) -> tuple[str, str]:
        """Write one confirmed item to the sheet. action: confirm | replace | addqty.
        Returns ("saved" | "conflict" | "invalid", message). "conflict" means the
        same SKU was already received today and staff must choose replace/addqty."""
        r = review(self.catalog, intake.fields)
        if not r.ok:
            return "invalid", ""
        today = self.sheet.today().isoformat()
        row = self._build_row(intake, r, today)
        qty = int(row.get("quantity") or 0)
        session = self.store.session(intake.session_id) if intake.session_id else None
        if not session or session.ended_at:
            return await self._write_row(intake, action, r, row, qty)   # no open session: write now
        # Owner rule: inside a session nothing goes to the sheet until End intake.
        conflicts = await self._today_conflicts(r.sku or "", intake.id)
        if action == "confirm" and conflicts:
            return "conflict", ""
        intended = action if conflicts and action in ("replace", "addqty") else "added"
        self.store.record_saved(intake.id, status="staged", action=intended, qty=qty, name=r.name or "",
                                sku=r.sku or "", hbb=r.hbb, hjb=r.hjb, receipt_date=today)
        target = str(conflicts[0].get("intake_id", "?")) if conflicts else ""
        what = {"added": "new line", "replace": f"will replace today's {target}",
                "addqty": f"will add to today's {target}"}[intended]
        return "saved", (f"📝 {intake.id} staged ({qty} pcs, {what}). Written to the sheet when you end intake."
                         f"\n🏷 {r.name or ''}\n🔖 {r.sku or ''}")

    async def _today_conflicts(self, sku: str, exclude_id: str | None = None) -> list[dict]:
        """Same SKU received today: rows already in the sheet plus items staged
        (confirmed, not yet written) in any open session."""
        if not sku:
            return []
        rows = await asyncio.to_thread(self.sheet.same_sku_today, sku)
        staged = [{"intake_id": i.id, "quantity": i.saved_qty, "staged": True}
                  for i in self.store.staged_today(sku, self.sheet.today().isoformat()) if i.id != exclude_id]
        return rows + staged

    async def _commit_session(self, session_id: int) -> tuple[int, list[str], str | None]:
        """Write the session's staged items to the sheet. New lines first, then
        Add qty / Replace (their target line then exists). Returns
        (written, notes, error). Safe to call again after an error."""
        staged = [i for i in self.store.session_items(session_id) if i.status == "staged"]
        staged.sort(key=lambda i: (i.saved_action != "added", i.created_at))
        written, notes = 0, []
        for i in staged:
            r = review(self.catalog, i.fields)
            row = self._build_row(i, r, i.receipt_date or self.sheet.today().isoformat())
            qty = int(row.get("quantity") or 0)
            action = {"added": "confirm", "replace": "replace", "addqty": "addqty"}.get(i.saved_action or "", "confirm")
            try:
                status, _ = await self._write_row(i, action, r, row, qty)
                if status == "conflict":
                    # Another session wrote the same SKU today since this was confirmed:
                    # treat it as more stock rather than overwrite someone else's line.
                    status, _ = await self._write_row(i, "addqty", r, row, qty)
                    notes.append(f"{i.id}: same SKU written today by another session, added to that line")
            except Exception as err:
                log.exception("Commit of %s failed", i.id)
                return written, notes, f"{type(err).__name__}: {err}"
            written += 1
        return written, notes, None

    def _build_row(self, intake: Intake, r, receipt_date: str) -> dict:
        row = to_import_row(self.catalog, intake.fields)
        notes = intake.fields.notes or ""
        row.update({
            "intake_id": intake.id,
            "logged_by": f"{intake.user_name} ({intake.user_id})",
            "logged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "photos": ", ".join(intake.photos),
            "preview_name": r.name or "",
            "preview_sku": r.sku or "",
            "notes": notes,
            "photo_dial_color": intake.fields.photo_dial_color or "",
            "photo_index_type": intake.fields.photo_index_type or "",
            "receipt_date": receipt_date,
            "barcode": intake.fields.barcode or "",
            "bezel_color": intake.fields.bezel_color or "",
            "index_color": intake.fields.index_color or "",
        })
        return row

    async def _write_row(self, intake: Intake, action: str, r, row: dict, qty: int) -> tuple[str, str]:
        # Same SKU already received TODAY -> staff chose Replace or Add qty.
        # Look it up again now: the day may have changed since the summary.
        today_rows = await asyncio.to_thread(self.sheet.same_sku_today, r.sku or "")
        if action in ("replace", "addqty") and today_rows:
            existing = today_rows[0]
            if action == "replace":
                row["notes"] = f"{row['notes']} [replaces {existing.get('intake_id', '?')}]".strip()
                await asyncio.to_thread(self.sheet.replace, existing["_row"], row)
                text = f"🔁 {intake.id} replaced today's {existing.get('intake_id', '?')} for {r.sku} ({qty} pcs)."
                saved_action, status = "replaced", "confirmed"
                # The replaced item no longer counts in its own session's summary.
                old = self.store.get(str(existing.get("intake_id", "")))
                if old and old.id != intake.id and old.saved_action:
                    self.store.record_saved(old.id, status="replaced", action="", qty=0, name=old.saved_name or "",
                                            sku=old.saved_sku or "", hbb=old.saved_hbb, hjb=old.saved_hjb)
            else:
                new_qty = await asyncio.to_thread(self.sheet.add_quantity, existing, qty, f"+{qty} ({intake.id})")
                text = f"➕ Added {qty} to today's {existing.get('intake_id', '?')} for {r.sku}: now {new_qty} pcs."
                saved_action, status = "merged", "merged"
            self.store.record_saved(intake.id, status=status, action=saved_action, qty=qty, name=r.name or "",
                                    sku=r.sku or "", hbb=r.hbb, hjb=r.hjb)
        elif action == "confirm" and today_rows:
            return "conflict", ""
        else:
            # New receipt line (a different date counts as a new receipt).
            await asyncio.to_thread(self.sheet.append, row)
            self.store.record_saved(intake.id, status="confirmed", action="added", qty=qty, name=r.name or "",
                                    sku=r.sku or "", hbb=r.hbb, hjb=r.hjb)
            text = f"✅ {intake.id} received ({qty} pcs) on {row['receipt_date']}, added to {self.sheet.tab_title()}."
        return "saved", f"{text}\n🏷 {r.name or ''}\n🔖 {r.sku or ''}"

    async def _apply_pick(self, message: Message, intake: Intake, picked: str) -> None:
        """Staff chose which existing product (or a new variant) this is."""
        f = intake.fields
        base = base_reference(self.catalog, f) or ""
        data = f.model_dump()
        sku = picked[len("new: "):] if picked.startswith("new: ") else picked
        parsed = parse_descriptor(self.catalog, sku[len(base):]) if sku.upper().startswith(base.upper()) else None
        if parsed is None:
            await message.reply_text("That choice no longer fits this item. Please check the details again.")
            return
        dial, index, crown = parsed
        data.update(dial_color=dial.name if dial else None, index_type=index.name if index else None,
                    crown_color=crown.name if crown else None,
                    reference_choice=sku if dial is None else None)
        self.store.update(intake.id, fields=ItemFields(**data))
        await self._send_summary(message, self.store.get(intake.id))

    # ---------- revoke ----------

    def _revoke_targets(self, target: str) -> list[Intake]:
        """Saved items for a group id, a group item id (…-3) or a single item id."""
        group = self.store.group(target)
        items = self.store.group_items(target) if group else [x for x in [self.store.get(target)] if x]
        return [i for i in items if i.status in ("confirmed", "merged", "staged") and i.saved_action]

    async def _revoke_plan(self, target: str) -> tuple[list[tuple[Intake, str, dict | None]], list[str]]:
        """[(item, what to do, located row)], plus warnings."""
        items = self._revoke_targets(target)
        ids = {i.id for i in items if i.status != "staged"}     # staged items were never written to the sheet
        rows = {str(r["intake_id"]): r for r in await asyncio.to_thread(self.sheet.find_rows, ids)} if ids else {}
        plan, warnings = [], []
        today = self.sheet.today().isoformat()
        for i in items:
            if i.status == "staged":
                plan.append((i, "unstage", {"staged": True}))
                continue
            if i.saved_action == "merged":
                row = await asyncio.to_thread(self.sheet.find_merge_target, i.id, i.saved_qty or 0)
                plan.append((i, "unmerge", row))
            else:
                row = rows.get(i.id)
                plan.append((i, "restore" if i.saved_action == "replaced" else "delete", row))
            if row and str(row.get("receipt_date", "")) < today:
                warnings.append(f"{i.id} was received on {row.get('receipt_date')}")
        return plan, warnings

    async def _revoke_request(self, msg: Message, target: str) -> None:
        plan, warnings = await self._revoke_plan(target)
        e = html.escape
        if not plan:
            await msg.reply_text(f"Nothing saved found for <code>{e(target)}</code>. Check the id in the "
                                 "confirmation message (e.g. 20261125-8a6b15, or 20261125-8a6b15-3 for one watch).",
                                 parse_mode=ParseMode.HTML)
            return
        lines = [f"🗑 <b>Revoke {e(target)}?</b>"]
        what = {"unstage": "taken off the stage (not in the sheet yet)",
                "delete": "line removed", "unmerge": "pcs taken off the line it was added to",
                "restore": "the line it replaced is put back"}
        for i, action, row in plan:
            name = e(i.saved_name or i.saved_sku or i.id)
            found = "" if row else " ⚠️ not found in the sheet (edited by hand?)"
            lines.append(f"• <code>{e(i.id)}</code> {name} · {i.saved_qty or 0} pcs — {what[action]}{found}")
        if warnings:
            lines.append("")
            lines.append("⚠️ " + "; ".join(e(w) for w in warnings) + ". If it was already imported into "
                         "accounting, revoking here does NOT remove it there — fix it in accounting too.")
        await msg.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton(f"🗑 Revoke {len(plan)}", callback_data=f"rv:{target}:go"),
            InlineKeyboardButton("Keep", callback_data=f"rv:{target}:keep")]]))

    async def _revoke_button(self, query, user) -> None:
        _, target, action = query.data.split(":")
        await query.answer()
        await query.edit_message_reply_markup(None)
        if action != "go":
            await query.message.reply_text("OK, nothing revoked.")
            return
        plan, _ = await self._revoke_plan(target)      # fresh: the sheet may have changed
        done, skipped, to_delete = [], [], []
        # In-place changes first; deletions last, all together bottom-up, so
        # deleting one row never shifts another row we still need to touch.
        for i, kind, row in plan:
            if not row:
                skipped.append(i.id)
                continue
            if kind == "unstage":
                pass                                          # never written: nothing to undo in the sheet
            elif kind == "delete":
                to_delete.append(row)
            elif kind == "unmerge":
                await asyncio.to_thread(self.sheet.take_quantity, row, i.saved_qty or 0, i.id)
            else:  # restore the row this item replaced
                old_id = re.search(r"\[replaces ([^\]]+)\]", str(row.get("notes", "")))
                old = self.store.get(old_id.group(1)) if old_id else None
                if old:
                    old_r = review(self.catalog, old.fields)
                    await asyncio.to_thread(self.sheet.rewrite_row, row,
                                            self._build_row(old, old_r, str(row.get("receipt_date", ""))))
                    self.store.record_saved(old.id, status="confirmed", action="added", qty=int(
                        to_import_row(self.catalog, old.fields)["quantity"] or 0), name=old_r.name or "",
                        sku=old_r.sku or "", hbb=old_r.hbb, hjb=old_r.hjb)
                else:
                    to_delete.append(row)
            self.store.update(i.id, status="revoked")
            done.append(i)
        if to_delete:
            await asyncio.to_thread(self.sheet.delete_rows, to_delete)
        if self.store.group(target) and not self._revoke_targets(target):
            self.store.update_group(target, status="revoked")
        log.info("User %s revoked %s: %s", user.id, target, [i.id for i in done])
        text = f"🗑 Revoked {len(done)} item(s), {sum(i.saved_qty or 0 for i in done)} pcs."
        if skipped:
            text += f"\n⚠️ Not found in the sheet, left as is: {', '.join(skipped)}"
        await query.message.reply_text(text)

    # ---------- multi-item photos ----------

    @staticmethod
    def _with_barcode(f: ItemFields, scanned: list[str]) -> ItemFields:
        """One item: the decoded barcode, else Claude's digits if the check digit fits (❓)."""
        code, unsure, note = choose_barcode(scanned, f.barcode)
        data = f.model_dump()
        data["barcode"] = code
        data["uncertain"] = [u for u in f.uncertain if u != "barcode"] + (["barcode"] if unsure else [])
        if note:
            data["notes"] = f"{f.notes or ''} [{note}]".strip()
        return ItemFields(**data)

    @staticmethod
    def _group_barcodes(items: list[ItemFields], scanned: list[str],
                        rec: bool = False) -> tuple[list[ItemFields], str | None]:
        """Several items in one photo: which barcode is whose can't be told from
        the decoder, so each item keeps the digits Claude placed on it only if
        the check digit fits; a decoded code confirms it (no ❓). Decoded codes
        no item got are listed for staff to place ("3 barcode …").

        With "rec barcode" and exactly as many decoded barcodes as watches, they
        are matched to watches, each marked ❓ because it is a guess staff should
        glance at: by position (each label to the nearest watch, using where
        Claude saw each watch) when every watch has a position, else in reading
        order (a row left to right, a stack top to bottom, a grid row by row)."""
        from .barcode import assign_by_position, gtin_ok
        if len(scanned) == len(items) > 1:
            points = getattr(scanned, "points", [])
            centres = [(f.photo_x, f.photo_y) if f.photo_x and f.photo_y else None for f in items]
            by_position = assign_by_position(points, centres) if points else None
            codes, how = (by_position, "matched to the nearest watch in the photo") if by_position else \
                (list(scanned), "assigned in reading order (a row left to right, a stack top to bottom)")
            out = []
            for f, code in zip(items, codes):
                data = f.model_dump()
                data["barcode"] = code
                data["uncertain"] = [u for u in f.uncertain if u != "barcode"] + ["barcode"]
                out.append(ItemFields(**data))
            return out, f"barcode: {how}; ❓ = check each against its tag, fix with \"3 barcode <digits>\""
        out, used = [], set()
        for f in items:
            data = f.model_dump()
            code = f.barcode if f.barcode and gtin_ok(f.barcode) else None
            if code and code in used:
                code = None  # the same code on two items: Claude guessed, leave both to staff
            data["barcode"] = code
            unsure = bool(code) and code not in scanned
            data["uncertain"] = [u for u in f.uncertain if u != "barcode"] + (["barcode"] if unsure else [])
            if code:
                used.add(code)
            out.append(ItemFields(**data))
        left = [c for c in scanned if c not in used]
        note = (f"barcode(s) in the photo not placed on an item: {', '.join(left)}. "
                f"Set one with e.g. \"2 barcode {left[0]}\"") if left else None
        if rec and not scanned:
            note = "barcode: none found in the photo; send closer photos of the bars or type \"3 barcode <digits>\""
        elif rec and len(scanned) != len(items):
            note = (f"barcode: found {len(scanned)} for {len(items)} watches, so I can't match them by position. "
                    + (note or "Set them by number, e.g. \"2 barcode <digits>\"."))
        return out, note

    async def _start_group(self, first: Message, user, session_id: int | None, base_id: str,
                           result: PhotoResult, caption: str | None, paths: list[str],
                           scanned: list[str] | None = None, rec: bool = False, structured=None) -> None:
        seen_items, barcode_note = self._group_barcodes(result.items, scanned or [], rec)
        read_as: list[str] = []
        if structured:
            items, total, unmatched = self._structured_items(structured, seen_items, result)
            rules = []
        else:
            common, rules = split_variant_lines(self.catalog, caption, parse_caption)
            cap, total = split_caption(parse_caption(self.catalog, common))
            cap = cap.model_copy(update={"barcode": None})  # one typed barcode can't be every watch's
            items = [seen.merged(cap) for seen in seen_items]
            items, unmatched = apply_rules(items, rules)
            read_as = [x for r in rules for x in r.read_as]
        items = [apply_sale_price(self.catalog, f) for f in items]
        barcode_note = "; ".join(filter(None, [barcode_note, self._fit_labels(items)])) or None
        gender_note = None
        # A label that spells the gender (MD / LD) gives it to a watch the caption left open.
        from .barcode import label_hints
        for n, f in enumerate(items):
            if not f.gender and f.barcode and (g := label_hints(f.barcode)[0]):
                items[n] = apply_change(f, {"gender": g})
                gender_note = "from the label code (MD = Gents, LD = Ladies)"
        if any(not f.gender for f in items):
            gender, gender_note = await self._suggest_gender(items[0])
            if gender:
                items = [f if f.gender else apply_change(f, {"gender": gender}) for f in items]
        # Still no gender: propose one from the estimated size (bigger = Gents), always shown as unsure.
        for n, g in gender_from_size(items).items():
            guess = apply_change(items[n], {"gender": g})
            items[n] = guess.model_copy(update={"uncertain": [*guess.uncertain, "gender"]})
        mismatch = unmatched.pop(-1, None)
        unused = unmatched.pop(-2, None)
        photo_count = unmatched.pop(-3, None)
        for n, problem in unmatched.items():
            note = f"{items[n].notes or ''} [caption: {problem}]".strip()
            items[n] = apply_change(items[n], {"notes": note})
        group_notes = " ".join(filter(None, [result.notes, *(f"[caption {x}]" for x in read_as),
                                             barcode_note and f"[{barcode_note}]",
                                             mismatch and f"[captionmismatch {mismatch}]",
                                             unused and f"[captionunused {unused}]",
                                             photo_count and f"[photocount {photo_count}]"])) or None
        self.store.create_group(base_id, first.chat_id, user.id, session_id, result.count, result.count_sure,
                                total, group_notes)
        if gender_note:
            self.store.update_group(base_id, gender_note=gender_note)
        for pos, f in enumerate(items, start=1):
            self.store.create(f"{base_id}-{pos}", first.chat_id, user.id, user.full_name, f, paths, session_id,
                              group_id=base_id, position=pos)
        await self._send_group_summary(first, base_id)

    def _structured_items(self, st, seen_items: list[ItemFields], result) -> tuple[list[ItemFields], int, dict]:
        """One item per caption line (qty from the line). Each takes the photo data (barcode, size,
        position) of the watch it matches by colour; the caption's values always win, the photo
        is only checked against them. Returns (items, total pcs, extra problems)."""
        matched = match_to_photo(st.lines, seen_items)
        items, problems = [], {}
        for n, (line, seen) in enumerate(zip(st.lines, matched)):
            f = (seen or ItemFields()).merged(line.fields).model_copy(update={"caption_line": line.text})
            if seen:
                diff = photo_differences(line, seen)
                if diff:
                    f = f.model_copy(update={"notes": f"{f.notes or ''} [captioncheck: photo shows "
                                                      f"{', '.join(diff)}]".strip()})
            items.append(f)
        seen_n = len(seen_items)
        if seen_n != st.total or not result.count_sure:
            problems[-3] = (f"the caption lists {st.total} pcs but I see {seen_n} watch(es) in the photo"
                            + ("" if result.count_sure else " (and I'm not sure of that count)"))
        return items, st.total, problems

    @staticmethod
    def _fit_labels(items: list[ItemFields]) -> str | None:
        """Label codes that spell the gender / dial (ACF1007MDBSSBA = Gents,
        black) settle which label belongs to which watch, better than position.
        Reorders the codes in place when that makes them agree with the caption;
        returns a note when it did or when some label still disagrees."""
        from .barcode import fit_to_labels, label_hints
        have = [n for n, f in enumerate(items) if f.barcode]
        if len(have) < 2 or not any(label_hints(items[n].barcode)[0] for n in have):
            return None
        codes = [items[n].barcode for n in have]
        order = fit_to_labels([items[n].gender for n in have], [items[n].photo_dial_color for n in have], codes)
        note = None
        if order != list(range(len(have))):
            for k, n in enumerate(have):
                items[n] = apply_change(items[n], {"barcode": codes[order[k]]}).model_copy(
                    update={"uncertain": [*items[n].uncertain, "barcode"]})
            note = "barcode: label codes (MD = Gents, LD = Ladies) reordered to fit the caption"
        bad = [str(n + 1) for n in have if (g := label_hints(items[n].barcode)[0]) and items[n].gender
               and g != items[n].gender]
        if bad:
            note = (note + "; " if note else "barcode: ") + \
                f"label of item {', '.join(bad)} says a different gender than the caption: check"
        return note

    async def _suggest_gender(self, f: ItemFields) -> tuple[str | None, str | None]:
        """Gender is never read from a photo. For an AC/EXP/CA model, propose
        the one gender its existing references already use (product master,
        then this sheet's history)."""
        brand = self.catalog.brands.get(f.brand)
        if not (brand and brand.uses_generated_sku and f.ref_code):
            return None, None
        prefix = f"{brand.code}{f.ref_code}".upper()
        label = f"{brand.code} {f.ref_code}"
        if self.master:
            try:
                products = await asyncio.to_thread(self.master.by_prefix, prefix)
                if g := gender_from_codes(prefix, [p.sku for p in products]):
                    return g, f"from existing {label} products"
            except MasterUnavailable:
                pass
        try:
            rows = await asyncio.to_thread(self.sheet._history)
            if g := gender_from_codes(prefix, [str(r.get("preview_sku", "")) for r in rows]):
                return g, f"from earlier {label} receipts"
        except Exception:
            log.exception("Gender lookup in the sheet failed")
        return None, None

    async def _prepare_group(self, group_id: str) -> tuple[list[Intake], dict[int, int], dict[str, str], dict[str, list[str]]]:
        """Descriptors within the photo, then the product master check per item.
        Returns (pending items, clashes {pos: other pos}, notes {id: note}, choices {id: options})."""
        items = [i for i in self.store.group_items(group_id) if i.status == "pending"]
        fixed, _ = descriptors_within_group(self.catalog, [i.fields for i in items])
        for i, f in zip(items, fixed):
            if f != i.fields:
                self.store.update(i.id, fields=f)
        notes, choices = {}, {}
        items = [self.store.get(i.id) for i in items]
        for n, i in enumerate(items):
            i2, note, opts = await self._resolve_reference(i)
            items[n] = i2
            if note:
                notes[i2.id] = note
            if opts:
                choices[i2.id] = opts
        _, clashes_idx = descriptors_within_group(self.catalog, [i.fields for i in items])
        clashes = {items[a].position: items[c].position for a, c in clashes_idx.items()}
        return items, clashes, notes, choices

    async def _send_group_summary(self, reply_to: Message, group_id: str) -> None:
        group = self.store.group(group_id)
        items, clashes, notes, choices = await self._prepare_group(group_id)
        e = html.escape
        if not items:
            self.store.update_group(group_id, status="done")
            await reply_to.reply_text("Nothing left in this group.")
            return
        first = items[0].fields
        gen_brand = self.catalog.brands.get(first.brand)
        r0 = review(self.catalog, first)
        lines = [f"🧺 <b>Group {e(group_id)}</b>: {e(first.brand or '?')} {e(first.ref_code or ('' if (gen_brand and gen_brand.uses_generated_sku) else first.manufacturer_sku) or '')}"
                 f" — {len(items)} item(s)"]
        prices = {i.fields.supplied_price or i.fields.selling_price for i in items}
        genders_all = {i.fields.gender for i in items}
        per_item = len(prices) > 1 or len(genders_all - {None}) > 1
        if per_item:
            lines.append("💰 Prices / gender per item (from the caption lines), see below.")
        elif r0.hjb:
            price = f"HLB/price Rp{(first.supplied_price or first.selling_price or 0):,.0f} each · "
            lines.append(f"💰 {price}{'HBB Rp%s · ' % format(r0.hbb, ',.0f') if r0.hbb is not None else ''}HJB Rp{r0.hjb:,.0f}")
        hint = self._tag_hint(group.notes or "", r0.hjb) if group.notes else None
        if hint:
            lines.append(hint)
        if any("Couldn't check the sheet" in n for n in notes.values()):
            lines.append("⚠️ Couldn't check the sheet for duplicate names right now: check for look-alikes by hand.")
        for corr in re.findall(r"\[caption ([^\]]*)\]", group.notes or ""):
            lines.append(f"✏️ {e(corr)}")
        mismatch = re.search(r"\[captionmismatch ([^\]]*)\]", group.notes or "")
        if mismatch:
            lines.append(f"❗ <b>{e(mismatch.group(1))}</b>")
        unused = re.search(r"\[captionunused ([^\]]*)\]", group.notes or "")
        if unused:
            lines.append(f"❗ <b>Caption line not used:</b> {e(unused.group(1))}. Fix the caption or set the watches by number.")
        used_lines: dict[str, list[int]] = {}
        for i in items:
            if i.fields.caption_line:
                used_lines.setdefault(i.fields.caption_line, []).append(i.position)
        if len(used_lines) > 1:
            lines.append("📝 Caption check: " + " · ".join(f"{e(k)} → {','.join(map(str, v))}" for k, v in used_lines.items()))
        for bc in re.findall(r"\[(barcode[^\]]*)\]", group.notes or ""):
            lines.append(f"▮ {e(bc)}")
        genders = {i.fields.gender for i in items}
        missing_g = [str(i.position) for i in items if not i.fields.gender]
        if missing_g and len(missing_g) == len(items):
            lines.append("❗ <b>Gender needed for all</b> — tap below (never read from the photo).")
        elif missing_g:
            lines.append(f"❗ <b>Gender missing for item {', '.join(missing_g)}</b> — tap below to set it "
                         f"(the others keep theirs).")
        else:
            src = f" ({e(group.gender_note)})" if group.gender_note else ""
            lines.append(f"Gender: <b>{e(', '.join(sorted(g for g in genders if g)))}</b>{src}")
        count_ok, count_line = count_check(group.seen_count, bool(group.count_sure), group.caption_total,
                                           bool(group.count_ok), [i.fields for i in items])
        photo_count = re.search(r"\[photocount ([^\]]*)\]", group.notes or "")
        if photo_count and not group.count_ok:
            count_ok = False
            count_line = (f"⚠️ <b>{e(photo_count.group(1))}</b>. Fix the caption (send again), remove extras "
                          f"(\"hapus 3\"), or tap the button if the caption is right.")
        lines += [count_line, ""]
        all_ok = count_ok and None not in genders and not mismatch and not unused
        size_warn = {items[k].position: v for k, v in size_check([i.fields for i in items]).items()}
        for i in items:
            f, r = i.fields, review(self.catalog, i.fields)
            parts = [x for x in (self.catalog.strap_types.get(f.strap_type) and self.catalog.strap_types.get(f.strap_type).code,
                                 f.strap_color, "Bd", f.case_color) if x]
            seen = f" · dial {e(f.photo_dial_color)}" if f.photo_dial_color else ""
            seen += f" · bezel {e(f.bezel_color)}" if f.bezel_color else ""
            seen += f" · index {e(f.index_type or '')} {e(f.index_color or '')}".rstrip() if f.index_color else ""
            seen += f" · ≈{f.photo_size_mm} mm" if f.photo_size_mm else ""
            unsure = " ❓" if f.uncertain else ""
            qty = f" ×{f.quantity}" if f.quantity is not None and f.quantity != 1 else ""
            tag = "📦" if "Restock" in notes.get(i.id, "") else "🆕" if "New product" in notes.get(i.id, "") else ""
            code = f" · ▮{e(f.barcode)}{' ❓' if 'barcode' in f.uncertain else ''}" if f.barcode else ""
            lines.append(f"<b>{i.position}.</b> {e(' '.join(parts))}{seen}{code}{unsure}{qty} {tag}")
            if per_item:
                g = self.catalog.genders.get(f.gender)
                money = (f"Rp{(f.supplied_price or f.selling_price):,.0f}" if (f.supplied_price or f.selling_price)
                         else "no price")
                hbb = f" (HBB Rp{r.hbb:,.0f})" if r.hbb is not None else ""
                lines.append(f"    {e(money)}{hbb} · {e(g.code if g else '? gender')}")
            if "[captioncheck:" in (f.notes or ""):
                chk = re.search(r"\[captioncheck: ([^\]]*)\]", f.notes).group(1)
                lines.append(f"    ⚠️ {e(chk)}: check the photo against the caption")
            if f.caption_line and len(used_lines) > 1:
                lines.append(f"    ↳ caption: {e(f.caption_line)}")
            if "[caption:" in (f.notes or ""):
                lines.append(f"    ⚠️ {e(f.notes[f.notes.index('[caption:') + 10:].rstrip(']'))} — "
                             f"reply with its price, e.g. \"{i.position} 1.234.000\"")
                all_ok = False
            if r.name:
                lines.append(f"    → <code>{e(r.name)}</code>")
                if r.sku:
                    lines.append(f"    🔖 <code>{e(r.sku)}</code>")
            problems = [err for err in r.errors if not err.startswith("gender")
                        and not (mismatch and err.startswith(("ref_code", "supplied_price")))]
            if i.position in clashes:
                problems.append(f"same code as item {clashes[i.position]}: if it's the same watch, "
                                f"\"hapus {i.position}\" and \"{clashes[i.position]} qty 2\"; else give its dial")
            if i.position in size_warn:
                problems.append(size_warn[i.position])
            if "gender" in f.uncertain and f.photo_size_mm and not mismatch:
                problems.append(f"gender guessed from the size (~{f.photo_size_mm} mm): "
                                f"reply \"{i.position} G\" or \"{i.position} L\" to set it")
            if i.id in choices:
                problems.append("which existing product? reply e.g. \"%d dial blue\"" % i.position)
            for p in problems:
                lines.append(f"    ⚠️ {e(p)}")
            if problems:
                all_ok = False
        lines += ["", "Fix one watch by its number: <code>3 dial black</code>, <code>2 qty 3</code>, "
                      "<code>hapus 5</code>. For all: <code>semua L</code>."]
        buttons: list[list[InlineKeyboardButton]] = []
        if None in genders:
            buttons.append([InlineKeyboardButton(t, callback_data=f"g:{group_id}:gender:{c}")
                            for t, c in (("G", "Gents"), ("L", "Ladies"), ("G/L", "Gents/Ladies"))])
        if not count_ok:
            pcs = sum(i.fields.quantity if i.fields.quantity is not None else DEFAULT_QUANTITY for i in items)
            buttons.append([InlineKeyboardButton(f"✅ {len(items)} items / {pcs} pcs is right",
                                                 callback_data=f"g:{group_id}:countok")])
        row = [InlineKeyboardButton("❌ Cancel all", callback_data=f"g:{group_id}:cancel")]
        if all_ok:
            row.insert(0, InlineKeyboardButton(f"✅ Confirm all {len(items)}", callback_data=f"g:{group_id}:confirm"))
        buttons.append(row)
        sent = await reply_to.reply_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                         reply_markup=InlineKeyboardMarkup(buttons))
        if group.message_id:
            try:
                await reply_to.get_bot().edit_message_reply_markup(group.chat_id, group.message_id, reply_markup=None)
            except Exception:
                pass
        self.store.update_group(group_id, message_id=sent.message_id)

    async def _group_text(self, msg: Message, group_id: str, typed: str) -> None:
        cmd = parse_command(typed)
        items = {i.position: i for i in self.store.group_items(group_id) if i.status == "pending"}
        if not cmd:
            await msg.reply_text("Start with the item number to fix one watch (e.g. <code>3 dial black</code>), "
                                 "or <code>semua …</code> for all.", parse_mode=ParseMode.HTML)
            return
        kind, n, rest = cmd
        wanted = n if kind in ("items", "swap") else [n] if kind in ("item", "remove") else []
        if any(x not in items for x in wanted):
            missing = ", ".join(str(x) for x in wanted if x not in items)
            await msg.reply_text(f"There's no item {missing} in this group.")
            return
        if kind == "remove":
            self.store.update(items[n].id, status="cancelled")
        elif kind == "swap":
            a, b = items[n[0]], items[n[1]]
            keys = ("gender", "supplied_price", "selling_price", "quantity")
            fa, fb = a.fields.model_dump(), b.fields.model_dump()
            self.store.update(a.id, fields=apply_sale_price(self.catalog, apply_change(a.fields, {k: fb[k] for k in keys})))
            self.store.update(b.id, fields=apply_sale_price(self.catalog, apply_change(b.fields, {k: fa[k] for k in keys})))
        else:
            targets = [items[x] for x in wanted] if wanted else list(items.values())
            change = quick_change(rest)
            for i in targets:
                if change:
                    fields = apply_change(i.fields, change)
                else:
                    try:
                        fields = await asyncio.to_thread(self.vision.correct, i.fields, rest)
                    except VisionError as err:
                        await msg.reply_text(f"Couldn't apply that to item {i.position}: {err}")
                        return
                # Staff have now set this item themselves: the caption mismatch is resolved.
                if fields.notes and "[caption:" in fields.notes:
                    fields = apply_change(fields, {"notes": re.sub(r"\s*\[caption:[^\]]*\]", "", fields.notes) or None})
                self.store.update(i.id, fields=apply_sale_price(self.catalog, fields))
        await self._send_group_summary(msg, group_id)

    async def _group_button(self, query) -> None:
        _, group_id, action, *arg = query.data.split(":")
        group = self.store.group(group_id)
        if not group or group.status != "pending":
            await query.answer("Already handled.")
            return
        items = [i for i in self.store.group_items(group_id) if i.status == "pending"]
        if action == "gender":
            # Fill in only the items without a gender; caption lines may have set the others.
            targets = [i for i in items if not i.fields.gender] or items
            for i in targets:
                self.store.update(i.id, fields=apply_change(i.fields, {"gender": arg[0]}))
            self.store.update_group(group_id, gender_note=None)
            await query.answer(arg[0])
            await self._send_group_summary(query.message, group_id)
        elif action == "countok":
            self.store.update_group(group_id, count_ok=1)
            await query.answer("OK")
            await self._send_group_summary(query.message, group_id)
        elif action == "cancel":
            for i in items:
                self.store.update(i.id, status="cancelled")
            self.store.update_group(group_id, status="cancelled")
            await query.answer("Cancelled.")
            await query.edit_message_reply_markup(None)
            await query.message.reply_text(f"❌ Group {group_id} cancelled — nothing written.")
        elif action in ("confirm", "confirm_add", "confirm_replace"):
            per_conflict = {"confirm": "confirm", "confirm_add": "addqty", "confirm_replace": "replace"}[action]
            if action == "confirm":
                conflicts = []
                for i in items:
                    sku = review(self.catalog, i.fields).sku or ""
                    if await self._today_conflicts(sku, i.id):
                        conflicts.append(i.position)
                if conflicts:
                    await query.answer()
                    await query.message.reply_text(
                        f"🔁 Item(s) {', '.join(map(str, conflicts))} were already received <b>today</b>. "
                        "Add these to today's lines, or replace them?", parse_mode=ParseMode.HTML,
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("➕ Add qty", callback_data=f"g:{group_id}:confirm_add"),
                            InlineKeyboardButton("🔁 Replace", callback_data=f"g:{group_id}:confirm_replace"),
                            InlineKeyboardButton("❌ Cancel all", callback_data=f"g:{group_id}:cancel")]]))
                    return
            await query.answer("Saving…")
            await query.edit_message_reply_markup(None)
            done, problems = [], []
            for i in items:
                status, text = await self._save_item(i, "confirm")
                if status == "conflict":
                    status, text = await self._save_item(i, per_conflict)
                (done if status == "saved" else problems).append((i, text))
            pcs = sum(int(review(self.catalog, i.fields).ok and (i.fields.quantity or DEFAULT_QUANTITY)) for i, _ in done)
            staged = any(text.startswith("📝") for _, text in done)
            where = "staged — written to the sheet when you end intake" if staged else f"saved to {self.sheet.tab_title()}"
            lines = [f"✅ Group {group_id}: {len(done)} item(s), {pcs} pcs {where}."]
            for i, _ in done:
                r = review(self.catalog, i.fields)
                lines.append(f"{i.position}. {r.name}  ·  {r.sku}")
            if problems:
                lines.append(f"⚠️ Not saved: {', '.join(str(i.position) for i, _ in problems)} — check them.")
            else:
                self.store.update_group(group_id, status="done")
            await query.message.reply_text("\n".join(lines))

    # ---------- summary ----------

    async def _resolve_reference(self, intake: Intake) -> tuple[Intake, str | None, list[str]]:
        intake, note, options = await self._resolve_reference_by_sku(intake)
        if not options and intake.fields.barcode and self.master:
            extra = await self._barcode_check(intake.fields.barcode, review(self.catalog, intake.fields).sku)
            note = " ".join(x for x in (note, extra) if x) or None
        return intake, note, options

    async def _barcode_check(self, code: str, sku: str | None) -> str | None:
        """Accounting keeps a barcode per product (not unique) and only warns on
        clashes, so warn here first, while the tag is still in hand."""
        try:
            products = await asyncio.to_thread(self.master.by_barcode, code)
        except MasterUnavailable as err:
            log.warning("Barcode check: %s", err)
            return None
        others = [p.sku for p in products if not sku or p.sku.upper() != sku.upper()]
        if not others:
            return None
        listed = ", ".join(f"<code>{html.escape(s)}</code>" for s in others[:5])
        return (f"⚠️ Barcode {html.escape(code)} is already on {listed} in accounting. Same product? "
                "Check the tag; it still imports, with a warning.")

    async def _resolve_reference_by_sku(self, intake: Intake) -> tuple[Intake, str | None, list[str]]:
        """Which product is this? Returns (intake, note, options). `options`
        is non-empty when staff must pick the product (no Confirm until then).

        With the accounting API configured, checks the product master: the
        importer restocks a reference it finds there and creates one it
        doesn't, so for AC/EXP/CA the descriptor (part of the reference) must
        be chosen here. Without it, falls back to the sheet's month tabs."""
        f = intake.fields
        if not review(self.catalog, f).ok:
            return intake, None, []
        if self.master:
            try:
                base = base_reference(self.catalog, f)
                if base:
                    products = await asyncio.to_thread(self.master.by_prefix, base)
                    m = match(self.catalog, f, products, base)
                    if m.fields != f:
                        self.store.update(intake.id, fields=m.fields)
                        intake = self.store.get(intake.id)
                    if m.kind in ("new", "restock"):
                        self.store.set_outcome(intake.id, m.kind)
                    if m.kind == "choose":
                        return intake, ("❔ <b>Which product is this?</b> Several existing AC/EXP/CA variants "
                                        "share this ref and strap/colors. Pick one below, or reply with its "
                                        "dial (e.g. \"dial blue\")."), m.options
                    return intake, m.note, []
                sku = review(self.catalog, f).sku
                if sku:
                    products = await asyncio.to_thread(self.master.by_prefix, sku)
                    hit = next((p for p in products if p.sku.upper() == sku.upper()), None)
                    self.store.set_outcome(intake.id, "restock" if hit else "new")
                    if hit:
                        qty = f", stock {hit.stock_quantity:g}" if isinstance(hit.stock_quantity, (int, float)) else ""
                        return intake, f"📦 Restock of existing <code>{html.escape(hit.sku)}</code>{qty}.", []
                    return intake, f"🆕 New product <code>{html.escape(sku)}</code>.", []
                return intake, None, []
            except MasterUnavailable as e:
                log.warning("%s; falling back to the sheet", e)
                fallback = "⚠️ Product master not reachable; checked this sheet's history instead."
        else:
            fallback = None
        intake, note = await self._apply_auto_descriptor(intake)
        return intake, " ".join(x for x in (fallback, note) if x) or None, []

    async def _apply_auto_descriptor(self, intake: Intake) -> tuple[Intake, str | None]:
        """Fallback without the product master: if this item would print the
        same name as a row in the sheet, add a descriptor from what Claude saw."""
        if not review(self.catalog, intake.fields).ok or intake.fields.dial_color:
            return intake, None
        try:
            clashes = await asyncio.to_thread(self.sheet.similar, to_import_row(self.catalog, intake.fields))
        except Exception:
            log.exception("Duplicate-name check failed")
            return intake, "⚠️ Couldn't check the sheet for duplicate names right now (not skipped silently): check this one by hand."
        result = auto_descriptor(self.catalog, intake.fields, clashes)
        if not result:
            return intake, None
        fields, text = result
        self.store.update(intake.id, fields=fields)
        ids = ", ".join(str(c.get("intake_id", "?")) for c in clashes)
        return self.store.get(intake.id), f"🔹 Added descriptor <code>{html.escape(text)}</code>: {html.escape(ids)} would otherwise print the same name."

    async def _send_summary(self, reply_to: Message, intake: Intake) -> None:
        intake, descriptor_note, choices = await self._resolve_reference(intake)
        f = intake.fields
        r = review(self.catalog, f)
        e = html.escape

        marked: list[str] = []  # fields actually shown with ❓

        def q(key: str) -> str:
            if key in f.uncertain:
                marked.append(key)
                return " ❓"
            return ""

        def line(label: str, value, key: str | None = None) -> str:
            mark = q(key) if key and value not in (None, "") else ""
            return f"{label}: <b>{e(str(value))}</b>{mark}" if value not in (None, "") else f"{label}: —"

        lines = [f"<b>Item {e(intake.id)}</b>",
                 line("Type", f.type or (self.catalog.brands.get(f.brand).kind if self.catalog.brands.get(f.brand) else None), "type"),
                 line("Brand", f.brand, "brand")]
        if (f.type or "watch") == "watch":
            lines += [line("Strap", f.strap_type, "strap_type"), line("Strap color", f.strap_color, "strap_color")]
        lines += [line("Case color", f.case_color, "case_color")]
        if (f.type or "watch") == "watch":
            lines.append(line("Gender", f.gender))
        for label, key in (("Bezel", "bezel_color"), ("Dial", "dial_color"), ("Index", "index_type"),
                            ("Index colour", "index_color"), ("Crown", "crown_color")):
            if getattr(f, key):
                lines.append(line(label, getattr(f, key), key))
        lines += [line("Ref code", f.ref_code), line("Mfr SKU", f.manufacturer_sku, "manufacturer_sku")]
        lines.append(line("Barcode", f.barcode, "barcode") if f.barcode
                     else "Barcode: — (none found; add with <code>barcode &lt;digits&gt;</code>)")
        if looks_mistyped(f.barcode):
            lines.append("⚠️ That barcode's check digit doesn't fit: probably a typo. Retype it if so.")
        if f.supplied_price:
            lines.append(line("Supplied price", f"Rp{f.supplied_price:,.0f}"))
        if f.selling_price:
            lines.append(line("Selling price", f"Rp{f.selling_price:,.0f}"))
        lines.append(line("Qty", f.quantity) if f.quantity is not None else f"Qty: <b>{DEFAULT_QUANTITY}</b> (default)")
        seen = " · ".join(x for x in (
            f.photo_dial_color and f"dial {e(f.photo_dial_color)}{q('photo_dial_color')}",
            f.photo_index_type and f"{e(f.photo_index_type)} index{q('photo_index_type')}") if x)
        if seen:
            lines.append(f"👁 Seen: {seen}")
        if r.hjb:
            hbb = f"HBB Rp{r.hbb:,.0f} · " if r.hbb is not None else ""
            lines.append(f"💰 {hbb}HJB Rp{r.hjb:,.0f}")
        if r.name:
            lines.append(f"🏷 <code>{e(r.name)}</code>")
        if r.sku:
            lines.append(f"🔖 <code>{e(r.sku)}</code>")
        if f.notes:
            lines.append(f"📝 {e(f.notes)}")
            hint = self._tag_hint(f.notes, r.hjb)
            if hint:
                lines.append(hint)
        same_sku: list = []
        if r.ok and not choices:
            try:
                same_sku = await self._today_conflicts(r.sku or "", intake.id)
                dupes = await asyncio.to_thread(self.sheet.similar, to_import_row(self.catalog, f))
            except Exception:  # sheet hiccups must not block the summary
                log.exception("Duplicate check failed")
                same_sku, dupes = [], []
            if same_sku:
                prev = same_sku[0]
                lines.append(f"🔁 SKU {e(r.sku)} was already received <b>today</b> ({e(str(prev.get('intake_id', '?')))}, "
                             f"{e(str(prev.get('quantity', '?')))} pcs). <b>Replace</b> if it's the same item logged "
                             f"twice; <b>Add qty</b> if it's another unit.")
            elif dupes and not self.master:
                last = dupes[-1]
                lines.append(f"⚠️ Same name as {e(str(last.get('intake_id', '?')))} (received "
                             f"{e(str(last.get('receipt_date') or last.get('_tab', '?')))}). Same model → this is a "
                             "restock, fine. A different model → reply with a descriptor, e.g. \"dial blue\".")
        if descriptor_note:
            lines.append(descriptor_note)
        if marked:
            lines.append("❓ = not sure from the photo. Check it; if it's wrong, reply e.g. \"case gold\".")
        if r.errors:
            lines.append("\n<b>Needed before saving:</b>")
            lines += [f"• {e(err)}" for err in r.errors]
        lines.append("\nReply to this message to correct anything.")

        buttons = [[InlineKeyboardButton("❌ Cancel", callback_data=f"cancel:{intake.id}")]]
        if r.ok and choices:
            buttons = [[InlineKeyboardButton(opt.replace("new: ", "🆕 "), callback_data=f"pick:{intake.id}:{opt}")]
                       for opt in choices] + buttons
        elif r.ok and same_sku:
            buttons[0][:0] = [InlineKeyboardButton("🔁 Replace", callback_data=f"replace:{intake.id}"),
                              InlineKeyboardButton("➕ Add qty", callback_data=f"addqty:{intake.id}")]
        elif r.ok:
            buttons[0].insert(0, InlineKeyboardButton("✅ Confirm", callback_data=f"confirm:{intake.id}"))
        sent = await reply_to.reply_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                         reply_markup=InlineKeyboardMarkup(buttons))
        if intake.message_id:
            try:  # Only the newest summary keeps working buttons.
                await reply_to.get_bot().edit_message_reply_markup(intake.chat_id, intake.message_id, reply_markup=None)
            except Exception:
                pass
        self.store.update(intake.id, message_id=sent.message_id)

    def _tag_hint(self, notes: str, hjb: float | None) -> str | None:
        """If the photo showed a tag cipher, check it against the computed HJB."""
        marker = "tag cipher:"
        low = notes.lower()
        if marker not in low:
            return None
        letters = notes[low.index(marker) + len(marker):].strip().split()[0].strip(".,;")
        tag_hjb = decode_cipher(self.catalog, letters)
        if tag_hjb is None:
            return None
        if hjb is None:
            return f"🔎 Tag {letters} = HJB ≈ Rp{tag_hjb:,.0f}"
        if int(hjb) // 1000 * 1000 != tag_hjb:
            return f"⚠️ Tag {letters} says HJB ≈ Rp{tag_hjb:,.0f}, but the price you typed gives Rp{hjb:,.0f}."
        return f"✔️ Tag {letters} matches the computed HJB."


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log the error and tell the sender, instead of silently dropping their photo."""
    log.error("Error while handling an update", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        reason = "Telegram was slow to respond" if isinstance(context.error, TimedOut) else "Something went wrong"
        try:
            await update.effective_message.reply_text(f"⚠️ {reason}. Nothing was saved — please send it again.")
        except Exception:
            log.exception("Couldn't send the error notice")


def build_application(settings: Settings) -> Application:
    catalog = Catalog.load()
    extras.apply(catalog, settings.data_dir / extras.FILE_NAME)
    store = Store(settings.data_dir / "intake.sqlite3")
    vision = Vision(catalog, settings.claude_model)
    sheet = Sheet(settings.google_credentials_file, settings.spreadsheet_id, settings.worksheet, settings.timezone)
    master = (ProductMaster(settings.accounting_api_url, settings.accounting_api_token)
              if settings.accounting_api_url and settings.accounting_api_token else None)
    if not master:
        log.warning("ACCOUNTING_API_URL/TOKEN not set: checking restocks against the sheet only")
    bot = IntakeBot(settings, catalog, store, vision, sheet, master)
    try:
        sheet.write_guide(sample_rows(catalog))
    except Exception:  # the guide is a convenience; never block startup on it
        log.exception("Couldn't write the Legend tab / header notes")

    # Telegram's default 5 s read timeout is too short for file downloads on
    # slower routes; a lost photo is worse than a slow one.
    async def set_commands(application: Application) -> None:
        from telegram import BotCommand
        try:
            await application.bot.set_my_commands([
                BotCommand("start", "Menu: intake, sales or other tasks"),
                BotCommand("jual", "Sales mode: record sales / receipt photos"),
                BotCommand("laba", "Gross profit: /laba, /laba kemarin, /laba bulan ini"),
                BotCommand("endsales", "End sales mode"),
                BotCommand("rekap", "Recap of this intake session"),
                BotCommand("end", "End intake and write to the sheet"),
                BotCommand("cek", "Check a SKU or model, e.g. /cek AC 5014"),
                BotCommand("revoke", "Undo a saved item or group by its id"),
                BotCommand("colors", "List colours (code + name)"),
                BotCommand("straps", "List strap types / materials (code + name)"),
                BotCommand("addcolor", "Add a colour: /addcolor RHD Rhodium"),
                BotCommand("addstrap", "Add a strap type: /addstrap TI Titanium Mesh"),
                BotCommand("sheet", "Which spreadsheet the bot writes to"),
                BotCommand("help", "Menu and help"),
            ])
        except Exception:
            log.exception("Couldn't set the command menu")

    app = (Application.builder().token(settings.telegram_token)
           .connect_timeout(15).read_timeout(30).write_timeout(30).pool_timeout(15)
           .get_updates_connect_timeout(15).get_updates_read_timeout(30)
           .post_init(set_commands)
           .build())
    app.add_handler(CommandHandler(["start", "help", "menu"], bot.start))
    app.add_handler(CommandHandler(["end", "selesai"], bot.end_command))
    app.add_handler(CommandHandler(["cek", "check"], bot.lookup_command))
    app.add_handler(CommandHandler(["revoke", "batal"], bot.revoke_command))
    app.add_handler(CommandHandler(["rekap", "recap", "staged"], bot.recap_command))
    app.add_handler(CommandHandler(["colors", "colours", "warna"], bot.colors_command))
    app.add_handler(CommandHandler(["straps", "materials", "bahan"], bot.straps_command))
    app.add_handler(CommandHandler(["addcolor", "addcolour"], bot.addcolor_command))
    app.add_handler(CommandHandler(["addstrap", "addmaterial"], bot.addstrap_command))
    app.add_handler(CommandHandler(["delcolor", "delcolour"], bot.delcolor_command))
    app.add_handler(CommandHandler(["delstrap"], bot.delstrap_command))
    app.add_handler(CommandHandler(["sheet", "file"], bot.sheet_command))
    app.add_handler(CommandHandler(["jual", "sales"], bot.sales_command))
    app.add_handler(CommandHandler(["laba", "profit"], bot.laba_command))
    app.add_handler(CommandHandler(["endsales"], bot.end_sales_command))
    app.add_handler(MessageHandler(filters.PHOTO, bot.photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot.text))
    app.add_handler(CallbackQueryHandler(bot.button))
    app.add_error_handler(on_error)
    from datetime import time as _time
    app.job_queue.run_daily(bot.remind_staged, time=_time(20, 0, tzinfo=ZoneInfo(settings.timezone)),
                            name="remind-staged")
    return app
