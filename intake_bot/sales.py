"""Sales: one message (or a photo of the POS receipt) per sale -> one row per
item in the "Sales YYYY-MM" tab, with cost and gross profit per piece.

Gross profit = qty × (selling price − unit cost): the same definition as the
accounting app's SaleItem::grossProfit() (MDR fees are not deducted).

Unit cost, best first:
 1. accounting's average cost (API `average_cost`, once accounting returns
    it): what accounting itself snapshots on a sale;
 2. HBB on the bot's latest intake row for that SKU;
 3. estimated from the price cipher in the product name ("… - DTMO"): HJB,
    then the brand's rule (List: × purchase discounts; Nett: ÷ (1 + markup)),
    accurate to about Rp1,000;
 4. typed by staff ("1 cost 450.000") — overrides all of the above;
 otherwise unknown: the row is written without a profit and counted as
 "pcs without cost", never guessed.

Claude only reads the receipt photo; product matching, cost and profit are
computed here.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import yaml
from pydantic import BaseModel, Field

from .barcode import from_text as barcode_from_text, gtin_ok
from .caption import parse_caption, parse_price
from .catalog import CONFIG_DIR, Catalog
from .lookup import build_prefix, matches_gender
from .master import Product, base_reference, parse_descriptor
from .naming import decode_cipher, descriptor_for_sku

MAX_OPTIONS = 8

SALES_COLUMNS = [
    "sale_id", "sold_on", "sold_at", "receipt_no", "line", "sku", "product_name", "brand", "qty",
    "unit_price", "line_total", "unit_cost", "cost_source", "line_cost", "gross_profit", "gp_per_pc",
    "margin_pct", "channel", "category", "payment", "customer", "customer_phone", "cashier",
    "logged_by", "logged_at", "photos", "notes",
]

COST_ACCOUNTING = "accounting avg cost"
COST_INTAKE = "intake HBB"
COST_CIPHER = "tag cipher (est.)"
COST_TYPED = "typed"


# ---------- config ----------

@dataclass(frozen=True)
class Named:
    name: str
    aliases: tuple[str, ...] = ()
    currency: str | None = None


class _Table:
    """Find channel / payment / category words in text; longest alias wins."""

    def __init__(self, items: list[Named]):
        self.items = items
        pairs = sorted(((a, it) for it in items for a in {it.name, *it.aliases}), key=lambda p: -len(p[0]))
        self._by_alias = {a.lower(): it for a, it in pairs}
        alt = "|".join(re.escape(a) for a, _ in pairs)
        self._re = re.compile(rf"(?<![\w])({alt})(?![\w])", re.IGNORECASE)

    def find(self, text: str) -> list[tuple[re.Match, Named]]:
        return [(m, self._by_alias[m.group(1).lower()]) for m in self._re.finditer(text)]

    def get(self, text: str) -> Named | None:
        hits = self.find(text)
        return hits[0][1] if hits else None

    def leading(self, text: str) -> tuple[Named, str] | None:
        m = self._re.match(text.strip())
        return (self._by_alias[m.group(1).lower()], text.strip()[m.end():]) if m else None


@dataclass(frozen=True)
class SalesConfig:
    channels: _Table
    payments: _Table
    categories: _Table
    default_channel: str
    default_payment: str
    default_category: str

    @classmethod
    def load(cls, config_dir: Path = CONFIG_DIR) -> "SalesConfig":
        raw = yaml.safe_load((config_dir / "sales.yaml").read_text(encoding="utf-8"))

        def table(key: str) -> _Table:
            return _Table([Named(r["name"], tuple(r.get("aliases") or ()), r.get("currency")) for r in raw[key]])
        return cls(table("channels"), table("payment_methods"), table("categories"),
                   raw["default_channel"], raw["default_payment"], raw["default_category"])


# ---------- model ----------

class SaleLine(BaseModel):
    text: str                                  # as typed / printed on the receipt
    qty: int = 1
    unit_price: Optional[float] = None
    barcode: Optional[str] = None
    cipher: Optional[str] = None               # "DTMO" from "… - DTMO"
    sku: Optional[str] = None
    name: Optional[str] = None                 # accounting's product name
    brand: Optional[str] = None
    stock: Optional[float] = None
    verified: bool = False                     # found in the accounting product master
    options: list[str] = Field(default_factory=list)   # SKUs staff must pick from
    cost: Optional[float] = None
    cost_source: str = ""
    note: str = ""

    @property
    def total(self) -> float:
        return self.qty * (self.unit_price or 0)

    @property
    def gp_per_pc(self) -> float | None:
        if self.unit_price is None or self.cost is None:
            return None
        return self.unit_price - self.cost


class Payment(BaseModel):
    method: str
    amount: Optional[float] = None
    default: bool = False                      # nothing typed: the configured default


class Sale(BaseModel):
    id: str
    sold_on: str                               # YYYY-MM-DD (local)
    sold_at: str = ""                          # HH:MM
    receipt_no: str = ""
    channel: str
    category: str
    customer: str = ""
    phone: str = ""
    cashier: str = ""
    source: str = "typed"                      # typed | receipt
    lines: list[SaleLine] = Field(default_factory=list)
    payments: list[Payment] = Field(default_factory=list)
    receipt_total: Optional[float] = None      # grand total printed on the receipt
    notes: str = ""
    photos: list[str] = Field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(line.total for line in self.lines)

    def problems(self) -> list[str]:
        """What blocks saving. Empty -> ✅ Save is offered."""
        out = []
        if not self.lines:
            out.append("No item: type the product and price, e.g. \"SRPD53K1 1.850.000\".")
        for n, line in enumerate(self.lines, start=1):
            if line.options:
                out.append(f"Item {n}: pick which product (buttons below).")
            elif not line.sku:
                out.append(f"Item {n}: product not recognised; reply \"{n} <Kode Barang>\".")
            if line.unit_price is None:
                out.append(f"Item {n}: price missing; reply \"{n} <price>\".")
        paid = [p.amount for p in self.payments]
        if self.lines and all(line.unit_price is not None for line in self.lines):
            if None in paid or abs(sum(a or 0 for a in paid) - self.total) > 0.5:
                out.append(f"Payments add up to {_rp(sum(a or 0 for a in paid))} but the items total "
                           f"{_rp(self.total)}: reply e.g. \"qris {_num(self.total)}\" or "
                           f"\"cash 500.000 + qris {_num(max(self.total - 500_000, 0))}\".")
        return out


def new_sale_id(day: date) -> str:
    return f"S{day:%Y%m%d}-{uuid.uuid4().hex[:6]}"


def _rp(v: float | None) -> str:
    return "—" if v is None else f"Rp{v:,.0f}"


def _num(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


# ---------- parsing typed sales ----------

_KEYWORD = re.compile(r"^\s*/?(?:jual|terjual|sale|sold|penjualan)(?![\w])[\s:,-]*", re.IGNORECASE)
_PRICE_TOKEN = re.compile(
    r"(?<![\w.,])(?:rp\.?\s*)?(\d{1,3}(?:[.,]\d{3})+(?:,-|,00)?|\d+(?:[.,]\d+)?\s*(?:k|rb|ribu|jt|juta)|\d{5,})"
    r"(?![\w.,])", re.IGNORECASE)
_QTY = re.compile(r"(?<![\w])(?:x\s?(\d{1,3})|(\d{1,3})\s?(?:pcs|pc|buah|x)|qty\s*[:=]?\s*(\d{1,3}))(?![\w])",
                  re.IGNORECASE)
_DATE = re.compile(r"(?<![\w])(?:tgl|tanggal|date)\s*[:.]?\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}(?:[/.-]\d{1,2}"
                   r"(?:[/.-]\d{2,4})?)?|kemarin|hari ini)(?![\w])|(?<![\w])(kemarin|yesterday)(?![\w])",
                   re.IGNORECASE)
_RECEIPT = re.compile(r"(?<![\w])(?:struk|nota|receipt|invoice|inv|no\.?\s*struk)\s*[:#.]?\s*([A-Za-z0-9-]{4,})",
                      re.IGNORECASE)
_PHONE = re.compile(r"(?<![\d+])((?:\+?62|0)8\d[\d\s-]{6,13}\d)(?!\d)")
_CUSTOMER = re.compile(r"(?<![\w])(?:cust|customer|pelanggan|pembeli|a\.?n\.?)\s*[:.]?\s+(.+)$", re.IGNORECASE)
_CIPHER_TAIL = re.compile(r"\s+-\s*([A-Za-z]{2,8})\.?\s*$")
_DIAL = re.compile(r"(?<![\w])(?:dial|di)\s*[:.]?\s*([A-Za-z][A-Za-z ]*?)(?=[\s.,]|$)", re.IGNORECASE)


def is_sale_text(text: str | None) -> bool:
    return bool(text and _KEYWORD.match(text))


def resolve_date(token: str, today: date) -> date | None:
    """'2026-11-28', '28/11', '28/11/26', '28' (this month, or last month if
    that day hasn't come yet), 'kemarin'."""
    t = token.strip().lower()
    if t in ("kemarin", "yesterday"):
        return today - timedelta(days=1)
    if t == "hari ini":
        return today
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", t):
            y, m, d = map(int, t.split("-"))
            return date(y, m, d)
        parts = [int(x) for x in re.split(r"[/.-]", t)]
        if len(parts) == 1:
            d = parts[0]
            candidate = today.replace(day=d)
            if candidate > today:  # "tgl 30" on the 1st: last month
                prev = today.replace(day=1) - timedelta(days=1)
                candidate = prev.replace(day=d)
            return candidate
        d, m = parts[0], parts[1]
        y = parts[2] if len(parts) == 3 else today.year
        y = y + 2000 if y < 100 else y
        candidate = date(y, m, d)
        if len(parts) == 2 and candidate > today:
            candidate = date(y - 1, m, d)
        return candidate
    except ValueError:
        return None


def _cut(text: str, m: re.Match) -> str:
    return text[:m.start()] + " " + text[m.end():]


@dataclass
class Extras:
    """Sale-level details found in a message (all optional)."""

    sold_on: date | None = None
    receipt_no: str | None = None
    channel: str | None = None
    category: str | None = None
    customer: str | None = None
    phone: str | None = None
    payments: list[Payment] | None = None       # explicit legs ("qris 1.000.000 + cash 500.000")
    bare_methods: list[str] | None = None       # methods named without an amount ("… qris")

    def any(self) -> bool:
        return any(v is not None for v in vars(self).values())


def take_extras(cfg: SalesConfig, text: str, today: date) -> tuple[Extras, str]:
    """Pull sale-level details out of one segment; returns (extras, rest)."""
    ex = Extras()
    rest = text
    if m := _DATE.search(rest):
        ex.sold_on = resolve_date(m.group(1) or m.group(2), today)
        rest = _cut(rest, m)
    if m := _RECEIPT.search(rest):
        ex.receipt_no = m.group(1).upper()
        rest = _cut(rest, m)
    for m, ch in reversed(cfg.channels.find(rest)):
        ex.channel = ex.channel or ch.name
        rest = _cut(rest, m)
    for m, cat in reversed(cfg.categories.find(rest)):
        ex.category = ex.category or cat.name
        rest = _cut(rest, m)
    if m := _CUSTOMER.search(rest):
        who = m.group(1)
        if p := _PHONE.search(who):
            ex.phone = re.sub(r"[\s-]", "", p.group(1))
            who = _cut(who, p)
        ex.customer = " ".join(who.split()) or None
        rest = rest[:m.start()]
    elif p := _PHONE.search(rest):
        ex.phone = re.sub(r"[\s-]", "", p.group(1))
        rest = _cut(rest, p)
        words = rest.split()
        if words and not _PRICE_TOKEN.search(rest) and not any(ch.isdigit() for ch in rest):
            ex.customer, rest = " ".join(words), ""          # "Budi 0812…": a name and a phone
    # A segment that starts with a payment method is the payment ("qris 1.000.000 + cash 500.000").
    if cfg.payments.leading(rest):
        legs = []
        for leg in re.split(r"\+|,(?!\d{3})|&", rest):
            hit = cfg.payments.leading(leg)
            if not hit:
                continue
            method, after = hit
            price = _PRICE_TOKEN.search(after)
            legs.append(Payment(method=method.name, amount=parse_price(price.group(1)) if price else None))
        if legs:
            ex.payments = legs
            return ex, ""
    named = cfg.payments.find(rest)
    if named:
        ex.bare_methods = [p.name for _, p in named]
        for m, _ in reversed(named):
            rest = _cut(rest, m)
    return ex, " ".join(rest.split())


def parse_item(text: str) -> SaleLine | None:
    """'SRPD53K1 1.850.000', 'AC 2682 x2 1jt', '4901234567894 1.200.000'."""
    rest = text
    code, rest = barcode_from_text(rest)
    price = None
    tokens = list(_PRICE_TOKEN.finditer(rest))
    if tokens:
        last = tokens[-1]
        digits = re.sub(r"\D", "", last.group(1))
        if not (code is None and digits == last.group(1) and len(digits) in (8, 12, 13, 14) and gtin_ok(digits)
                and len(tokens) == 1):
            price = parse_price(last.group(1))
            rest = _cut(rest, last)
    if code is None:
        for t in re.findall(r"(?<![\w.,])\d{8,14}(?![\w.,])", rest):
            if gtin_ok(t):
                code = t
                rest = rest.replace(t, " ", 1)
                break
    qty = 1
    if m := _QTY.search(rest):
        qty = int(next(g for g in m.groups() if g))
        rest = _cut(rest, m)
    rest = re.sub(r"(?<![\w])(?:rp\.?|@|harga)(?![\w])", " ", rest, flags=re.IGNORECASE)
    rest = " ".join(rest.split()).strip(" ,;-")
    if not rest and not code:
        return None
    return SaleLine(text=rest or code, qty=qty, unit_price=price, barcode=code)


def parse_sale(cfg: SalesConfig, text: str, today: date, sale_id: str | None = None) -> Sale:
    """A typed sale. Segments are lines, " / " or ";". Lines are not matched to
    products yet (see resolve_line)."""
    body = _KEYWORD.sub("", text, count=1)
    sale = Sale(id=sale_id or new_sale_id(today), sold_on=today.isoformat(), channel=cfg.default_channel,
                category=cfg.default_category)
    bare: list[str] = []
    legs: list[Payment] | None = None
    for seg in (s.strip() for s in re.split(r"\n|\s/\s|;", body)):
        if not seg:
            continue
        ex, rest = take_extras(cfg, seg, today)
        apply_extras(sale, ex, settle=False)
        if ex.payments:
            legs = ex.payments
        bare += ex.bare_methods or []
        if rest and (item := parse_item(rest)):
            sale.lines.append(item)
    if legs:
        sale.payments = legs
    elif bare:
        sale.payments = [Payment(method=m) for m in dict.fromkeys(bare)]
    settle_payments(cfg, sale)
    return sale


def apply_extras(sale: Sale, ex: Extras, settle: bool = True, cfg: SalesConfig | None = None) -> list[str]:
    """Set what `ex` carries; returns what changed (for the reply)."""
    changed = []
    if ex.sold_on:
        sale.sold_on = ex.sold_on.isoformat()
        changed.append(f"date {sale.sold_on}")
    if ex.receipt_no:
        sale.receipt_no = ex.receipt_no
        changed.append(f"receipt {ex.receipt_no}")
    if ex.channel:
        sale.channel = ex.channel
        changed.append(ex.channel)
    if ex.category:
        sale.category = ex.category
        changed.append(ex.category)
    if ex.customer:
        sale.customer = ex.customer
        changed.append(f"customer {ex.customer}")
    if ex.phone:
        sale.phone = ex.phone
        changed.append(f"phone {ex.phone}")
    if ex.payments:
        sale.payments = ex.payments
        changed.append("payment")
    elif ex.bare_methods:
        sale.payments = [Payment(method=m) for m in dict.fromkeys(ex.bare_methods)]
        changed.append("payment")
    if settle and cfg:
        settle_payments(cfg, sale)
    return changed


def settle_payments(cfg: SalesConfig, sale: Sale) -> None:
    """No payment named -> the default (Cash) for the full amount. One leg
    without an amount -> whatever the others leave."""
    if not sale.payments:
        sale.payments = [Payment(method=cfg.default_payment, default=True)]
    open_legs = [p for p in sale.payments if p.amount is None]
    if len(open_legs) == 1 and all(line.unit_price is not None for line in sale.lines):
        known = sum(p.amount or 0 for p in sale.payments if p.amount is not None)
        open_legs[0].amount = max(sale.total - known, 0)
    elif not open_legs and len(sale.payments) == 1 and sale.payments[0].default:
        sale.payments[0].amount = sale.total


def apply_correction(cfg: SalesConfig, sale: Sale, text: str, today: date) -> tuple[list[str], set[int]] | None:
    """A reply to a sale card. Returns (what changed, line numbers whose product
    must be looked up again), or None if nothing was understood.

    '2 900.000' price · '2 x2' qty · '2 cost 450.000' cost · '2 SRPD53K1' product
    · 'hapus 2' · 'tambah AC 1044 1.180.000' / '+ …' new item
    · 'qris' / 'cash 500.000 + qris 1.350.000' · 'shopee id' · 'reseller'
    · 'tgl 28' · 'cust Budi 0812…' · 'struk 2026…'."""
    t = " ".join(text.split())
    if m := re.match(r"^(?:hapus|remove|hps|delete)\s+(\d{1,2})$", t, re.IGNORECASE):
        n = int(m.group(1))
        if 1 <= n <= len(sale.lines):
            sale.lines.pop(n - 1)
            settle_payments(cfg, _reset_default_payment(sale))
            return [f"item {n} removed"], set()
        return None
    if m := re.match(r"^(?:tambah|add|\+)\s*(.+)$", t, re.IGNORECASE):
        item = parse_item(m.group(1))
        if not item:
            return None
        sale.lines.append(item)
        settle_payments(cfg, _reset_default_payment(sale))
        return [f"item {len(sale.lines)} added"], {len(sale.lines)}
    if m := re.match(r"^#?(\d{1,2})[.):]?\s+(.+)$", t):
        n, what = int(m.group(1)), m.group(2)
        if not 1 <= n <= len(sale.lines):
            return None
        line = sale.lines[n - 1]
        if c := re.match(r"^(?:cost|modal|hpp|hbb)\s*[:=]?\s*(.+)$", what, re.IGNORECASE):
            price = parse_price(c.group(1).strip())
            if price is None:
                return None
            line.cost, line.cost_source = price, COST_TYPED
            return [f"item {n} cost {_rp(price)}"], set()
        changed, relook = [], set()
        rest = what
        if q := _QTY.search(rest):
            line.qty = int(next(g for g in q.groups() if g))
            changed.append(f"item {n} qty {line.qty}")
            rest = _cut(rest, q)
        item = parse_item(rest) if rest.strip() else None
        if item is None and (p := _PRICE_TOKEN.search(rest)):
            item = SaleLine(text="", unit_price=parse_price(p.group(1)))
        if item is None and not changed:
            return None
        if item and item.unit_price is not None:
            line.unit_price = item.unit_price
            changed.append(f"item {n} price {_rp(item.unit_price)}")
        product_text = item.text if item and item.text != item.barcode else None
        if item and (item.barcode or (product_text and re.search(r"[A-Za-z]", product_text)
                                      and re.search(r"\d", product_text))):
            sale.lines[n - 1] = line.model_copy(update={
                "text": product_text or line.text, "barcode": item.barcode, "sku": None, "name": None,
                "options": [], "verified": False, "cost": None if line.cost_source != COST_TYPED else line.cost,
                "cost_source": "" if line.cost_source != COST_TYPED else COST_TYPED, "cipher": None, "note": ""})
            changed.append(f"item {n} product")
            relook.add(n)
        if not changed:
            return None
        settle_payments(cfg, _reset_default_payment(sale))
        return changed, relook
    ex, rest = take_extras(cfg, t, today)
    if not ex.any() or rest:
        return None
    changed = apply_extras(sale, ex, settle=False)
    settle_payments(cfg, sale)
    return changed, set()


def _reset_default_payment(sale: Sale) -> Sale:
    """The total changed: a single default or single-method payment follows it."""
    if len(sale.payments) == 1:
        sale.payments[0].amount = None
    return sale


# ---------- receipt photos ----------

def from_receipt(cfg: SalesConfig, read, today: date, sale_id: str | None = None) -> Sale:
    """A Sale from vision.ReceiptRead (what Claude copied off the receipt)."""
    sold_on = resolve_date(read.date, today) if read.date else None
    sale = Sale(id=sale_id or new_sale_id(sold_on or today), sold_on=(sold_on or today).isoformat(),
                sold_at=read.time[:5], receipt_no=read.receipt_no.strip(), channel=cfg.default_channel,
                category=cfg.default_category, customer=read.customer.strip(), cashier=read.cashier.strip(),
                source="receipt", receipt_total=read.grand_total or None)
    if ch := cfg.channels.get(read.store):
        sale.channel = ch.name
    for r in read.lines:
        qty = r.qty or 1
        price = r.unit_price or (r.line_total / qty if r.line_total else None)
        sale.lines.append(SaleLine(text=" ".join(r.name.split()), qty=qty, unit_price=price))
    notes = []
    for p in read.payments:
        method = cfg.payments.get(p.method)
        if method:
            sale.payments.append(Payment(method=method.name, amount=p.amount or None))
        else:
            notes.append(f"payment \"{p.method}\" not recognised")
    if read.handwritten:
        notes.append(f"handwritten: {read.handwritten}")
    if read.notes:
        notes.append(read.notes)
    discount = sale.total - (read.grand_total or sale.total)
    if read.grand_total and discount > 0.5 and sale.lines:
        spread_discount(sale, discount)
        notes.append(f"receipt discount {_rp(discount)} spread over the items")
    sale.notes = "; ".join(notes)
    settle_payments(cfg, sale)
    return sale


def spread_discount(sale: Sale, discount: float) -> None:
    """A whole-receipt discount lowers each item's price in proportion, so the
    items add up to what was paid (and the profit is real)."""
    total = sale.total
    left = discount
    for n, line in enumerate(sale.lines):
        if n == len(sale.lines) - 1:
            cut = left / line.qty
        else:
            cut = round(discount * line.total / total / line.qty)
            left -= cut * line.qty
        line.unit_price = round((line.unit_price or 0) - cut, 2)


# ---------- product matching ----------

Lookup = Callable[[str], list[Product]]


def _brand_of(catalog: Catalog, text: str) -> str | None:
    words = text.split()
    for n in (3, 2, 1):
        if len(words) >= n and (b := catalog.brands.get(" ".join(words[:n]))):
            return b.name
    return None


def _dial(catalog: Catalog, text: str):
    for m in _DIAL.finditer(text):
        words = m.group(1).split()
        for n in range(len(words), 0, -1):
            if c := catalog.colors.get(" ".join(words[:n])):
                return c
    return None


def _found(line: SaleLine, p: Product, catalog: Catalog, note: str = "") -> SaleLine:
    return line.model_copy(update={
        "sku": p.sku, "name": p.name or None, "stock": p.stock_quantity, "verified": True, "options": [],
        "brand": _brand_of(catalog, p.name or "") or line.brand, "note": note,
        **({"cost": p.average_cost, "cost_source": COST_ACCOUNTING}
           if p.average_cost is not None and line.cost_source != COST_TYPED else {})})


def _narrow(catalog: Catalog, products: list[Product], text: str, prefix: str, gender: str | None) -> list[Product]:
    """Keep the products whose name mentions every colour typed ("AC 1044 rose gold")."""
    out = [p for p in products if matches_gender(prefix, p.sku, gender)]
    spans: list[tuple[int, int, str]] = []
    for c in sorted(catalog.colors.items, key=lambda c: -len(c.name)):   # "rose gold" before "gold"
        for pat, flags in ((re.escape(c.name), re.IGNORECASE), (re.escape(c.code), 0)):
            for m in re.finditer(rf"(?<![\w]){pat}(?![\w])", text, flags):
                if not any(s <= m.start() and m.end() <= e for s, e, _ in spans):
                    spans.append((m.start(), m.end(), c.code))
    colours = {code for _, _, code in spans}
    if colours:
        named = [p for p in out if all(re.search(rf"(?<![A-Za-z]){c}(?![A-Za-z])", p.name or "") for c in colours)]
        out = named or out
    return out


def resolve_line(catalog: Catalog, line: SaleLine, by_prefix: Lookup | None,
                 by_barcode: Lookup | None = None) -> SaleLine:
    """Which product is this line? Sets sku/name/stock (verified when found in
    accounting), or `options` when staff must pick. by_prefix None = no
    accounting API: the SKU is worked out from the text, unverified."""
    text = line.text
    cipher = line.cipher
    if m := _CIPHER_TAIL.search(text):
        if decode_cipher(catalog, m.group(1)) is not None:
            cipher = m.group(1).upper()
            text = text[:m.start()]
    line = line.model_copy(update={"cipher": cipher, "brand": line.brand or _brand_of(catalog, text)})

    if line.barcode and by_barcode:
        hits = by_barcode(line.barcode)
        if len(hits) == 1:
            return _found(line, hits[0], catalog)
        if len(hits) > 1:
            return line.model_copy(update={"options": [p.sku for p in hits][:MAX_OPTIONS],
                                           "note": f"barcode {line.barcode} is on {len(hits)} products"})

    f = parse_caption(catalog, text)
    dial = _dial(catalog, text)
    base = base_reference(catalog, f)
    if base:
        want = base + (descriptor_for_sku(dial, None, None) if dial else "")
        if by_prefix is None:
            return line.model_copy(update={"sku": want, "note": "not checked against accounting"})
        variants = [p for p in by_prefix(base) if parse_descriptor(catalog, p.sku[len(base):]) is not None]
        exact = next((p for p in variants if p.sku.upper() == want.upper()), None)
        if exact:
            return _found(line, exact, catalog)
        if not dial:
            plain = next((p for p in variants if p.sku.upper() == base.upper()), None)
            if plain:
                return _found(line, plain, catalog)
        if len(variants) == 1:
            return _found(line, variants[0], catalog, "closest match in accounting")
        if variants:
            return line.model_copy(update={"options": [p.sku for p in variants][:MAX_OPTIONS]})
        return line.model_copy(update={"sku": want, "note": "not in accounting"})

    prefix, _, gender = build_prefix(catalog, text)
    prefix = re.sub(r"[^A-Z0-9-]", "", prefix.upper())
    if len(prefix) < 3:
        return line.model_copy(update={"note": "can't tell which product"})
    if by_prefix is None:
        return line.model_copy(update={"sku": prefix, "note": "not checked against accounting"})
    products = by_prefix(prefix)
    exact = next((p for p in products if p.sku.upper() == prefix), None)
    if exact:
        return _found(line, exact, catalog)
    products = _narrow(catalog, products, text, prefix, gender)
    if len(products) == 1:
        return _found(line, products[0], catalog, "closest match in accounting")
    if products:
        return line.model_copy(update={"options": [p.sku for p in products][:MAX_OPTIONS]})
    return line.model_copy(update={"sku": prefix, "note": "not in accounting"})


# ---------- cost ----------

def cost_from_cipher(catalog: Catalog, brand_name: str | None, cipher: str | None) -> float | None:
    """HJB from the tag cipher, back to HBB by the brand's pricing rule."""
    brand = catalog.brands.get(brand_name) if brand_name else None
    hjb = decode_cipher(catalog, cipher) if cipher else None
    if not brand or hjb is None:
        return None
    if brand.scheme == "list":
        cost = float(hjb)
        for d in brand.purchase_discounts:
            cost *= 1 - d
        return round(cost)
    if brand.scheme == "nett":
        return round(hjb / (1 + (brand.markup or 0)))
    return None  # SALE brands: no formula


def fill_cost(catalog: Catalog, line: SaleLine, intake_hbb: float | None) -> SaleLine:
    if line.cost is not None and line.cost_source in (COST_TYPED, COST_ACCOUNTING):
        return line
    if intake_hbb is not None:
        return line.model_copy(update={"cost": intake_hbb, "cost_source": COST_INTAKE})
    cipher = line.cipher
    if not cipher and line.name and (m := _CIPHER_TAIL.search(line.name)):
        cipher = m.group(1).upper()
    est = cost_from_cipher(catalog, line.brand or _brand_of(catalog, line.name or line.text), cipher)
    if est is not None:
        return line.model_copy(update={"cost": est, "cost_source": COST_CIPHER})
    return line.model_copy(update={"cost": None, "cost_source": ""})


# ---------- sheet rows and totals ----------

def to_rows(sale: Sale, logged_by: str, logged_at: str) -> list[dict]:
    rows = []
    payment = " + ".join(f"{p.method} {_num(p.amount or 0)}" for p in sale.payments)
    for n, line in enumerate(sale.lines, start=1):
        gp = line.gp_per_pc
        rows.append({
            "sale_id": sale.id, "sold_on": sale.sold_on, "sold_at": sale.sold_at, "receipt_no": sale.receipt_no,
            "line": n, "sku": line.sku or "", "product_name": line.name or line.text, "brand": line.brand or "",
            "qty": line.qty, "unit_price": _clean(line.unit_price), "line_total": _clean(line.total),
            "unit_cost": _clean(line.cost), "cost_source": line.cost_source,
            "line_cost": _clean(line.cost * line.qty if line.cost is not None else None),
            "gross_profit": _clean(gp * line.qty if gp is not None else None), "gp_per_pc": _clean(gp),
            "margin_pct": round(100 * gp / line.unit_price, 1) if gp is not None and line.unit_price else "",
            "channel": sale.channel, "category": sale.category, "payment": payment, "customer": sale.customer,
            "customer_phone": sale.phone, "cashier": sale.cashier, "logged_by": logged_by, "logged_at": logged_at,
            "photos": ", ".join(sale.photos), "notes": "; ".join(x for x in (sale.notes, line.note) if x),
        })
    return rows


def _clean(v: float | None):
    if v is None:
        return ""
    v = round(v, 2)
    return int(v) if float(v).is_integer() else v


def _f(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@dataclass
class Totals:
    sales: int = 0
    pcs: int = 0
    revenue: float = 0.0
    cost: float = 0.0            # of the pieces whose cost is known
    gross_profit: float = 0.0    # of the pieces whose cost is known
    revenue_costed: float = 0.0
    pcs_no_cost: int = 0
    estimated_pcs: int = 0       # cost from the tag cipher

    @property
    def margin(self) -> float | None:
        return 100 * self.gross_profit / self.revenue_costed if self.revenue_costed else None


def totals(rows: list[dict]) -> Totals:
    t = Totals()
    ids = set()
    for r in rows:
        qty = int(_f(r.get("qty")) or 0)
        ids.add(r.get("sale_id"))
        t.pcs += qty
        revenue = _f(r.get("line_total")) or 0.0
        t.revenue += revenue
        gp = _f(r.get("gross_profit"))
        if gp is None:
            t.pcs_no_cost += qty
            continue
        t.gross_profit += gp
        t.cost += _f(r.get("line_cost")) or 0.0
        t.revenue_costed += revenue
        if r.get("cost_source") == COST_CIPHER:
            t.estimated_pcs += qty
    t.sales = len(ids - {None, ""})
    return t


# ---------- "laba" (profit) queries ----------

_LABA = re.compile(r"^/?(?:laba|profit|untung|gp)(?![\w])\s*(.*)$", re.IGNORECASE | re.DOTALL)
_MONTHS = {m: n for n, names in enumerate(
    [("jan", "januari", "january"), ("feb", "februari", "february"), ("mar", "maret", "march"),
     ("apr", "april"), ("mei", "may"), ("jun", "juni", "june"), ("jul", "juli", "july"),
     ("agu", "agt", "agustus", "aug", "august"), ("sep", "september"), ("okt", "oktober", "oct", "october"),
     ("nov", "november"), ("des", "desember", "dec", "december")], start=1) for m in names}


def parse_profit_query(text: str, today: date) -> tuple[str, str] | None:
    """'laba' -> ('day', today); 'laba kemarin'; 'laba 28'; 'laba 2026-11-28';
    'laba bulan ini' / 'laba 2026-11' / 'laba nov' -> ('month', 'YYYY-MM').
    None if the text isn't a laba command or can't be read."""
    m = _LABA.match(text.strip())
    if not m:
        return None
    arg = " ".join(m.group(1).lower().split())
    if arg in ("", "hari ini", "today"):
        return "day", today.isoformat()
    if arg in ("bulan ini", "month", "this month", "bulan"):
        return "month", f"{today:%Y-%m}"
    if arg in ("bulan lalu", "last month"):
        return "month", f"{today.replace(day=1) - timedelta(days=1):%Y-%m}"
    if re.fullmatch(r"\d{4}-\d{1,2}", arg):
        y, mo = map(int, arg.split("-"))
        return ("month", f"{y:04d}-{mo:02d}") if 1 <= mo <= 12 else None
    words = arg.split()
    if words and words[0] in _MONTHS:
        mo = _MONTHS[words[0]]
        y = int(words[1]) if len(words) > 1 and words[1].isdigit() else today.year
        if len(words) == 1 and mo > today.month:
            y -= 1
        return "month", f"{y:04d}-{mo:02d}"
    day = resolve_date(arg, today)
    return ("day", day.isoformat()) if day else None
