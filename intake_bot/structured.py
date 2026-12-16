"""The fixed caption pattern for AC / EXP / CA:

    [brand] [model]                                          (header line)
    [qty] pcs [strap type] [strap colour] Bd [case colour]
        [Bz bezel / dial / index / crown] [gender] [price]              (one line per variant)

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
               "(qty pcs, strap type, strap colour, Bd, case colour, then Bz bezel / dial / index / crown if "
               "it tells watches apart, gender, price; one line per variant)")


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


# Shop shorthand. "Kombi" is the two-tone bracelet (strap type Rantai Kombi); a leading SS
# ("SS Kombi RG") only says it is steel and is absorbed. The strap colour of a Kombi is its accent.
_KOMBI = {"kombi", "combi", "dt", "twotone", "two-tone"}
_COLOR_ALIAS = {"rg": "Rose Gold", "rosegold": "Rose Gold", "rsg": "Rose Gold", "gd": "Gold",
                "slv": "Silver", "sil": "Silver", "blk": "Black", "wht": "White"}


def _norm(word: str) -> str:
    return word.lower().strip(",;")


def _take_color(catalog: Catalog, words: list[str]):
    """A colour by name, code or shop shorthand (RG, Sil, Blk) -> (colour, rest)."""
    if words and (name := _COLOR_ALIAS.get(_norm(words[0]))):
        if (item := catalog.colors.get(name)):
            return item, words[1:]
    return _take(catalog.colors, words)


def _take_strap(catalog: Catalog, words: list[str]):
    """Strap type, with Kombi / Combi / DT / Two tone = Rantai Kombi (also after SS)."""
    ws = list(words)
    if len(ws) > 1 and _norm(ws[0]) in ("ss", "stainless") and (_norm(ws[1]) in _KOMBI or _norm(ws[1]) == "two"):
        ws = ws[1:]
    if ws and _norm(ws[0]) in _KOMBI:
        return catalog.strap_types.get("Rantai Kombi"), ws[1:]
    if len(ws) > 1 and _norm(ws[0]) == "two" and _norm(ws[1]) in ("tone", "tone,"):
        return catalog.strap_types.get("Rantai Kombi"), ws[2:]
    return _take(catalog.strap_types, words)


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

    # The strap / case part is read in order; the first thing that doesn't fit ends the check of the
    # line, so one typo isn't followed by a pile of consequences.
    def stop(msg: str):
        return None, [f"\"{text}\": {msg}"]

    strap, words = _take_strap(catalog, words)
    if not strap:
        return stop(f"strap type not recognised ('{words[0] if words else ''}'); use SS, LS, RB, Kombi …")
    data["strap_type"] = strap.name
    strap_col, words = _take_color(catalog, words)
    if not strap_col:
        return stop(f"strap colour not recognised ('{words[0] if words else ''}')")
    data["strap_color"] = strap_col.name
    if words and _norm(words[0]) in ("ceramic", "mica"):
        code, kind = ("SC", "Stainless St. Ceramic") if _norm(words[0]) == "ceramic" else ("SM", "Stainless St. Mica")
        shown = words[1] if len(words) > 1 and _take_color(catalog, words[1:])[0] else "<colour>"
        return stop(f"'{words[0]}' after the strap colour: steel + {words[0].lower()} is its own strap type "
                    f"({kind}, code {code}). Write it as the strap type, e.g. \"1pcs {code} {shown.title()} Bd … "
                    f"dial … G 0.000.000\" (strap colour = the {words[0].lower()} colour)")
    if not (words and _norm(words[0]) in ("bd", "bd.", "case")):
        return stop("\"Bd\" (then the case colour) is missing after the strap colour")
    case_col, words = _take_color(catalog, words[1:])
    if not case_col:
        return stop(f"case colour after Bd not recognised ('{words[0] if words else ''}')")
    data["case_color"] = case_col.name

    # dial / crown / index identifiers, then gender and price in either order
    while words:
        w = _norm(words[0])
        if w in ("bz", "bezel") and len(words) > 1:
            col, rest = _take_color(catalog, words[1:])
            if col:
                data["bezel_color"] = col.name
                words = rest
                continue
            problems.append(f"bezel colour '{words[1]}' not recognised")
            words = words[2:]
            continue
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
            col, rest = _take_color(catalog, words[1:])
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
