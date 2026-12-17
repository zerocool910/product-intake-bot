"""Deterministic parsing of the photo caption.

Staff type something like:
    "Seiko 1.250.000 sku SRPD53K1 G ss silver bd silver 1pcs"
    "AC 950k ref 1007 L leather black bd rose gold qty 2"
    "Seiko JD 250k sku QXA756W bd white"            (clock)
Strap/colors follow the tag-name order: {strap type} {strap color} bd {case color}.
Anything found here overrides what the vision model proposed, so a caption
alone is enough when the photo can't be read.
"""

from __future__ import annotations

import re

from .catalog import Catalog
from .barcode import from_text as barcode_from_text
from .item import ItemFields

_PRICE = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(jt|juta|k|rb|ribu)?(?![\w.,])",
    re.IGNORECASE,
)
_QTY = re.compile(
    r"\b(?:qty|jumlah|pcs|pc)\s*[:=]?\s*(\d+)\b"          # qty 2, pcs 2
    r"|(?<![\w.,])(\d+)\s*(?:pcs|pc|pieces|units?|buah)\b"  # 1pcs, 2 pcs, 3 buah (not the "000" of 1.000.000)
    r"|\bx\s?(\d+)\b",                                    # x2
    re.IGNORECASE)
_BD = r"(?:bd|bodi|body|case)"
_REF = re.compile(r"\bref\s*[:=]?\s*([A-Za-z0-9]+)\b", re.IGNORECASE)
_SKU = re.compile(r"\bsku\s*[:=]?\s*([A-Za-z0-9-]+)\b", re.IGNORECASE)
_CLOCK = re.compile(r"\b(jd|clock|jam dinding|dinding|wall clock)\b", re.IGNORECASE)
_GENDER = re.compile(r"(?<!\w)(G/L|gents|ladies|men|women|pria|wanita|unisex|G|L)(?!\w)")
_GENDER_MAP = {"g/l": "Gents/Ladies", "gents": "Gents", "men": "Gents", "pria": "Gents", "g": "Gents",
               "ladies": "Ladies", "women": "Ladies", "wanita": "Ladies", "l": "Ladies", "unisex": "All"}
_MULT = {"jt": 1_000_000, "juta": 1_000_000, "k": 1_000, "rb": 1_000, "ribu": 1_000}


def parse_price(text: str) -> float | None:
    """Largest money-looking number in the text, in Rupiah.

    Accepts 1.250.000 / 1,250,000 / 1250000 / 1250k / 1,25jt. Bare numbers
    under 10,000 without a suffix are ignored (they're quantities or
    ref numbers, not prices).
    """
    best = None
    for m in _PRICE.finditer(text):
        raw, suffix = m.group(1), (m.group(2) or "").lower()
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
            value = float(re.sub(r"[.,]", "", raw))
        else:
            value = float(raw.replace(",", "."))
        if suffix:
            value *= _MULT[suffix]
        elif value < 10_000:
            continue
        best = value if best is None or value > best else best
    return best


def _alternation(table) -> str:
    """Regex alternation of a lookup table's names and codes, longest first so
    "rose gold" wins over "gold" and "stainless st. mica" over "stainless st."."""
    keys = {k.lower() for item in table.items for k in (item.name, item.code) if k}
    return "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))


def parse_attributes(catalog: Catalog, text: str) -> tuple[dict, str]:
    """Strap type, strap color and case color, in tag-name order:
    "ss silver bd silver", "leather black bd rose gold", or just "bd white"
    (clocks). Names or codes, any case. Returns (fields, text with the match
    removed)."""
    strap, color = _alternation(catalog.strap_types), _alternation(catalog.colors)
    b = r"(?<![\w.])"   # word start
    e = r"(?![\w])"     # word end ("st." already ends in a dot)
    full = re.compile(rf"{b}({strap}){e}\s+({color}){e}\s+{_BD}\s+({color}){e}", re.IGNORECASE)
    case_only = re.compile(rf"{b}{_BD}\s+({color}){e}", re.IGNORECASE)
    out: dict = {}
    if m := full.search(text):
        out["strap_type"] = catalog.strap_types.get(m.group(1)).name
        out["strap_color"] = catalog.colors.get(m.group(2)).name
        out["case_color"] = catalog.colors.get(m.group(3)).name
    elif m := case_only.search(text):
        out["case_color"] = catalog.colors.get(m.group(1)).name
    if m:
        text = text[:m.start()] + " " + text[m.end():]
    return out, text


_DESCRIPTOR_KEY = {"bz": "bezel", "bezel": "bezel", "di": "dial", "dial": "dial", "idx": "index", "index": "index",
                   "cr": "crown", "crown": "crown"}


def parse_descriptors(catalog: Catalog, text: str) -> tuple[dict, str]:
    """Unique Descriptor words typed in a free-text caption: "bz blk", "dial white", "idx baton rg",
    "crown rg" (bezel / dial / index [type] [colour] / crown). Only after an explicit keyword, so ordinary
    words are never read as a colour. Returns (fields, text with them removed)."""
    from .structured import _take, _take_color   # same shorthand (RG, Blk …) as the pattern captions
    words, out, kept, i = text.split(), {}, [], 0
    while i < len(words):
        key = _DESCRIPTOR_KEY.get(words[i].lower().strip(",;"))
        if key and i + 1 < len(words):
            rest = words[i + 1:]
            if key == "index":
                item, after = _take(catalog.index_types, rest)
                col, after2 = _take_color(catalog, after if item else rest)
                if item:
                    out["index_type"] = item.name
                if col:
                    out["index_color"] = col.name
                if item or col:
                    i = len(words) - len(after2 if col else after)
                    continue
            else:
                col, after = _take_color(catalog, rest)
                if col:
                    out[{"bezel": "bezel_color", "dial": "dial_color", "crown": "crown_color"}[key]] = col.name
                    i = len(words) - len(after)
                    continue
        kept.append(words[i])
        i += 1
    return out, " ".join(kept)


def parse_caption(catalog: Catalog, text: str | None) -> ItemFields:
    if not text:
        return ItemFields()
    out: dict = {}

    # Strip ref/sku/qty first so their digits aren't read as a price.
    rest = text
    code, rest = barcode_from_text(rest)
    if code:
        out["barcode"] = code
    if m := _REF.search(rest):
        out["ref_code"] = m.group(1).upper()
        rest = rest.replace(m.group(0), " ")
    if m := _SKU.search(rest):
        out["manufacturer_sku"] = m.group(1).upper()
        rest = rest.replace(m.group(0), " ")
    if m := _QTY.search(rest):
        out["quantity"] = int(m.group(1) or m.group(2) or m.group(3))
        rest = rest.replace(m.group(0), " ")

    attrs, rest = parse_attributes(catalog, rest)
    out.update(attrs)
    descriptors, rest = parse_descriptors(catalog, rest)
    out.update(descriptors)

    # "Ac 5014": for AC/EXP/CA the model token right after the brand is the
    # ref code (staff rarely type "ref"). Taken out before the price is read.
    if "ref_code" not in out:
        for b in catalog.brands.items:
            if not b.uses_generated_sku:
                continue
            keys = sorted(filter(None, (b.name, b.code, *b.aliases)), key=len, reverse=True)
            alt = "|".join(re.escape(k) for k in keys)
            m = re.search(rf"(?<!\w)(?:{alt})\s+([0-9A-Z]*\d[0-9A-Z]*)(?![\w.,])", rest, re.IGNORECASE)
            if m and not re.fullmatch(r"\d+(?:k|rb|jt|juta|ribu)", m.group(1), re.IGNORECASE) \
                    and not (m.group(1).isdigit() and int(m.group(1)) >= 10_000):
                out["ref_code"] = m.group(1).upper()
                rest = rest[:m.start(1)] + " " + rest[m.end(1):]
                break

    if (price := parse_price(rest)) is not None:
        out["supplied_price"] = price

    # Brand: longest name/code/alias that appears as whole words.
    lowered = f" {' '.join(rest.lower().split())} "
    candidates = []
    for b in catalog.brands.items:
        for key in filter(None, (b.name, b.code, *b.aliases)):
            if f" {key.lower()} " in lowered:
                candidates.append((len(key), b))
    if candidates:
        brand = max(candidates, key=lambda c: c[0])[1]
        out["brand"] = brand.name
        if brand.kind == "clock":
            out["type"] = "clock"

    # "JD" / "clock" marks a clock (e.g. "Seiko JD"); it's not part of a brand name.
    if _CLOCK.search(rest):
        out["type"] = "clock"

    if m := _GENDER.search(rest):
        token = m.group(1)
        # Single letters only count when typed upper-case, to avoid matching words.
        if len(token) > 1 or token.isupper():
            out["gender"] = _GENDER_MAP[token.lower()]

    return ItemFields(**out)


def apply_sale_price(catalog: Catalog, fields: ItemFields) -> ItemFields:
    """For SALE brands the typed number is the selling price, not supplied_price."""
    brand = catalog.brands.get(fields.brand)
    if brand and brand.scheme == "sale" and fields.supplied_price and not fields.selling_price:
        data = fields.model_dump()
        data["selling_price"], data["supplied_price"] = data["supplied_price"], None
        return ItemFields(**data)
    return fields
