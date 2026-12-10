"""The fixed caption pattern for AC / EXP / CA:

    [brand] [model]                                          (header line)
    [qty] pcs [strap type] [strap colour] Bd [case colour]
        [dial / crown / index] [gender] [price]              (one line per variant)

    AC 6141MD
    1 pcs SS Silver Bd Silver dial White G 1.900.000
    1 pcs SS Black Bd Rose Gold G 2.100.000

Everything is read by position and checked against the catalogue, nothing is
guessed: a word that isn't a strap type / colour / gender / price is an error
for that line. A bare "new product" line is accepted and ignored (the product
master decides new or restock). The photo only has to agree with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import permutations

from .caption import parse_price
from .catalog import Catalog
from .item import ItemFields

_QTY = re.compile(r"^\s*(\d{1,3})\s*(?:pcs|pc|pcs\.|buah|unit)\b\s*", re.I)
_NEW = re.compile(r"^\W*(?:new\s+product|produk\s+baru|new)\W*$", re.I)
_GENDER = {"g": "Gents", "gents": "Gents", "pria": "Gents", "men": "Gents",
           "l": "Ladies", "ladies": "Ladies", "wanita": "Ladies", "women": "Ladies",
           "a": "Gents/Ladies", "g/l": "Gents/Ladies", "unisex": "Gents/Ladies"}
FORMAT_HELP = ("Caption pattern for AC / EXP / CA:\n"
               "<code>AC 6141MD</code>\n"
               "<code>1 pcs SS Silver Bd Silver dial White G 1.900.000</code>\n"
               "<code>1 pcs SS Black Bd Rose Gold G 2.100.000</code>\n"
               "(qty pcs, strap type, strap colour, Bd, case colour, then dial / crown / index if it tells "
               "watches apart, gender, price; one line per variant)")


@dataclass
class Line:
    text: str
    quantity: int
    fields: ItemFields


@dataclass
class Structured:
    brand: str
    ref_code: str
    lines: list[Line] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(l.quantity for l in self.lines)


def _norm(word: str) -> str:
    return word.lower().strip(",;")


def _take(lookup, words: list[str]):
    """Longest run of leading words that names a catalogue item -> (item, rest)."""
    for n in range(min(len(words), 4), 0, -1):
        item = lookup.get(" ".join(words[:n]).strip(",;"))
        if item:
            return item, words[n:]
    return None, words


def _header(catalog: Catalog, line: str):
    """(brand, ref) for "AC 6141MD", else None. Only AC / EXP / CA brands."""
    words = line.split()
    if len(words) < 2 or parse_price(line) is not None and re.search(r"\d[.,]\d{3}", line):
        return None
    for b in catalog.brands.items:
        if not b.uses_generated_sku:
            continue
        keys = sorted(filter(None, (b.name, b.code, *b.aliases)), key=len, reverse=True)
        for k in keys:
            kw = k.split()
            if [w.lower() for w in words[:len(kw)]] == [w.lower() for w in kw] and len(words) == len(kw) + 1:
                ref = words[len(kw)].upper()
                if re.fullmatch(r"[0-9A-Z]*\d[0-9A-Z]*", ref):
                    return b, ref
    return None


def parse_line(catalog: Catalog, brand, ref: str, raw: str) -> tuple[Line | None, list[str]]:
    """One variant line -> (Line, problems)."""
    text = " ".join(raw.split())
    problems: list[str] = []
    m = _QTY.match(text)
    if not m:
        return None, [f"\"{text}\": it must start with the quantity, e.g. \"1 pcs …\""]
    qty, words = int(m.group(1)), text[m.end():].split()
    if qty < 1:
        return None, [f"\"{text}\": quantity must be at least 1"]
    data: dict = {"type": "watch", "brand": brand.name, "ref_code": ref, "quantity": qty}

    strap, words = _take(catalog.strap_types, words)
    if strap:
        data["strap_type"] = strap.name
    else:
        problems.append(f"strap type not recognised ('{words[0] if words else ''}')")
    strap_col, words = _take(catalog.colors, words)
    if strap_col:
        data["strap_color"] = strap_col.name
    elif strap:
        problems.append(f"strap colour not recognised ('{words[0] if words else ''}')")
    if words and _norm(words[0]) in ("bd", "bd.", "case"):
        words = words[1:]
        case_col, words = _take(catalog.colors, words)
        if case_col:
            data["case_color"] = case_col.name
        else:
            problems.append(f"case colour after Bd not recognised ('{words[0] if words else ''}')")
    else:
        problems.append("\"Bd\" (then the case colour) is missing after the strap colour")

    # dial / crown / index identifiers, then gender and price in either order
    while words:
        w = _norm(words[0])
        if w in ("dial", "crown", "index") and len(words) > 1:
            if w == "index":
                item, rest = _take(catalog.index_types, words[1:])
                if item:
                    data["index_type"] = item.name
                    words = rest
                    continue
                problems.append(f"index '{words[1]}' not recognised")
                words = words[2:]
                continue
            col, rest = _take(catalog.colors, words[1:])
            if col:
                data["dial_color" if w == "dial" else "crown_color"] = col.name
                words = rest
                continue
            problems.append(f"{w} colour '{words[1]}' not recognised")
            words = words[2:]
            continue
        idx, rest = _take(catalog.index_types, words)
        if idx:
            data["index_type"] = idx.name
            words = rest
            continue
        if w in _GENDER and "gender" not in data and (len(words[0]) > 1 or words[0].isupper()):
            data["gender"] = _GENDER[w]
            words = words[1:]
            continue
        price = parse_price(words[0])
        if price is not None and "supplied_price" not in data:
            data["supplied_price"] = price
            words = words[1:]
            continue
        problems.append(f"'{words[0]}' not understood")
        words = words[1:]
    if "gender" not in data:
        problems.append("gender (G / L) is missing")
    if "supplied_price" not in data:
        problems.append("price is missing")
    if problems:
        return None, [f"\"{text}\": " + "; ".join(problems)]
    return Line(text, qty, ItemFields(**data)), []


def parse_structured(catalog: Catalog, caption: str | None) -> Structured | None:
    """None when the caption isn't in the pattern (the usual parser takes over).
    A caption that starts like the pattern but has bad lines comes back with `problems`."""
    if not caption:
        return None
    rows = [r for r in caption.splitlines() if r.strip()]
    if len(rows) < 2:
        return None
    head = _header(catalog, " ".join(rows[0].split()))
    if not head or not _QTY.match(" ".join(rows[1].split())):
        return None
    brand, ref = head
    out = Structured(brand.name, ref)
    for raw in rows[1:]:
        if _NEW.match(raw):
            continue
        line, problems = parse_line(catalog, brand, ref, raw)
        if line:
            out.lines.append(line)
        out.problems += problems
    return out


def _agreement(line: Line, seen: ItemFields) -> int:
    def same(a, b):
        return bool(a and b and a.lower() == b.lower())
    f = line.fields
    return (2 * same(f.strap_color, seen.strap_color) + 2 * same(f.case_color, seen.case_color)
            + same(f.dial_color, seen.photo_dial_color) + same(f.strap_type, seen.strap_type))


def match_to_photo(lines: list[Line], seen: list[ItemFields]) -> list[ItemFields | None]:
    """For each line, the watch in the photo it describes (the first of its pieces).
    Pieces are matched by colour agreement, ties keep the photo's reading order
    (top to bottom); None when the pieces don't add up to the watches seen."""
    slots = [i for i, l in enumerate(lines) for _ in range(l.quantity)]
    if len(slots) != len(seen) or len(seen) > 8:
        return [None] * len(lines)
    best, best_score = tuple(range(len(seen))), -1
    for perm in permutations(range(len(seen))):
        score = sum(_agreement(lines[slots[k]], seen[j]) for k, j in enumerate(perm))
        if score > best_score:
            best, best_score = perm, score
    out: list[ItemFields | None] = [None] * len(lines)
    for k, j in enumerate(best):
        if out[slots[k]] is None:
            out[slots[k]] = seen[j]
    return out


def photo_differences(line: Line, seen: ItemFields) -> list[str]:
    """What the photo shows that disagrees with the caption line (colours Claude read)."""
    f, out = line.fields, []
    for label, want, got in (("strap", f.strap_color, seen.strap_color), ("case", f.case_color, seen.case_color),
                             ("dial", f.dial_color, seen.photo_dial_color)):
        if want and got and want.lower() != got.lower():
            out.append(f"{label} {got} (caption {want})")
    return out
