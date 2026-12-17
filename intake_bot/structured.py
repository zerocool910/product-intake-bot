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


def _load_shorthand() -> dict:
    """config/shorthand.yaml -> {"strap_types": {alias_words: name}, "colors": {...}}."""
    import yaml
    from .catalog import CONFIG_DIR
    raw = yaml.safe_load((CONFIG_DIR / "shorthand.yaml").read_text(encoding="utf-8")) or {}
    return {kind: {tuple(a.lower().split()): name for name, aliases in (raw.get(kind) or {}).items()
                   for a in aliases} for kind in ("strap_types", "colors")}


_SHORTHAND = _load_shorthand()


# Descriptor keywords: the short forms are the ones printed in names / SKUs (bz, di, idx, cr).
_KEYWORD = {"idx": "index", "di": "dial", "cr": "crown"}


def _norm(word: str) -> str:
    return word.lower().strip(",;")


def _by_alias(lookup, kind: str, words: list[str]):
    """Longest leading run of words that is a shorthand alias -> (item, rest), else (None, words)."""
    table = _SHORTHAND[kind]
    for n in range(min(len(words), 4), 0, -1):
        name = table.get(tuple(_norm(w) for w in words[:n]))
        if name and (item := lookup.get(name)):
            return item, words[n:]
    return None, words


def _take_color(catalog: Catalog, words: list[str]):
    """A colour by name, code or shop shorthand (RG, Sil, Blk) -> (colour, rest)."""
    item, rest = _by_alias(catalog.colors, "colors", words)
    return (item, rest) if item else _take(catalog.colors, words)


def _take_strap(catalog: Catalog, words: list[str]):
    """Strap type by catalogue name/code (anything in codes.yaml) or shorthand alias; longest wins."""
    a_item, a_rest = _by_alias(catalog.strap_types, "strap_types", words)
    c_item, c_rest = _take(catalog.strap_types, words)
    if a_item and (not c_item or len(a_rest) <= len(c_rest)):
        return a_item, a_rest
    return c_item, c_rest


def _suggest(catalog: Catalog, token: str) -> str:
    """" — did you mean RG (Rose Gold)?" for a near-miss colour. Only a hint, never applied."""
    import difflib
    names = {c.name.lower(): c.name for c in catalog.colors.items}
    names.update({c.code.lower(): c.name for c in catalog.colors.items})
    names.update({" ".join(a): n for a, n in _SHORTHAND["colors"].items()})
    hit = difflib.get_close_matches(_norm(token), list(names), n=1, cutoff=0.5)
    if not hit:
        return ""
    return f"; did you mean {hit[0].upper() if len(hit[0]) <= 3 else names[hit[0]]} ({names[hit[0]]})?"


def _strap_help(catalog: Catalog) -> str:
    return ", ".join(f"{s.code} ({s.name})" for s in catalog.strap_types.items)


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
        return stop(f"strap type not recognised ('{words[0] if words else ''}'); use one of: {_strap_help(catalog)}")
    data["strap_type"] = strap.name
    strap_col, words = _take_color(catalog, words)
    if not strap_col:
        return stop(f"strap colour not recognised ('{words[0] if words else ''}'){_suggest(catalog, words[0] if words else '')}")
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
        return stop(f"case colour after Bd not recognised ('{words[0] if words else ''}'){_suggest(catalog, words[0] if words else '')}")
    data["case_color"] = case_col.name

    # dial / crown / index identifiers, then gender and price in either order
    while words:
        w = _KEYWORD.get(_norm(words[0]), _norm(words[0]))   # idx = index, di = dial, cr = crown
        if w in ("bz", "bezel") and len(words) > 1:
            col, rest = _take_color(catalog, words[1:])
            if col:
                data["bezel_color"] = col.name
                words = rest
                continue
            problems.append(f"bezel colour '{words[1]}' not recognised{_suggest(catalog, words[1])}")
            words = words[2:]
            continue
        if w in ("dial", "crown", "index") and len(words) > 1:
            if w == "index":
                # type, colour, or both ("index Baton", "index RG", "index Baton RG"; accounting b7e4b25)
                item, rest = _take(catalog.index_types, words[1:])
                col, rest2 = _take_color(catalog, rest if item else words[1:])
                if item:
                    data["index_type"] = item.name
                if col:
                    data["index_color"] = col.name
                if item or col:
                    words = rest2 if col else rest
                    continue
                problems.append(f"index '{words[1]}' not recognised; give a type "
                                f"({', '.join(catalog.index_types.names())}) and/or a colour{_suggest(catalog, words[1])}")
                words = words[2:]
                continue
            col, rest = _take_color(catalog, words[1:])
            if col:
                data["dial_color" if w == "dial" else "crown_color"] = col.name
                words = rest
                continue
            problems.append(f"{w} colour '{words[1]}' not recognised{_suggest(catalog, words[1])}")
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
        if re.fullmatch(r"\d+([.,]\d+)+", words[0]):
            problems.append(f"'{words[0]}' not understood (too many digits? a price looks like 1.450.000)")
        else:
            problems.append(f"'{words[0]}' not understood")
        words = words[1:]
    # The Unique Descriptor is cumulative (accounting ProductNamingService): bezel stands alone,
    # dial -> index type -> crown each need the one before.
    has_index = data.get("index_type") or data.get("index_color")
    if has_index and not data.get("dial_color"):
        problems.append("index needs a dial colour first (descriptor order: dial, then index, then crown)")
    if data.get("crown_color") and not has_index:
        problems.append("crown needs dial colour and an index (type and/or colour) first (order: dial, index, crown), "
                        "e.g. \"dial White index Baton crown Rose Gold\"")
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
