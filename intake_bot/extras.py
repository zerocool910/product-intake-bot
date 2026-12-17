"""Colours and strap types added from Telegram (/addcolor, /addstrap).

The tables in config/codes.yaml mirror accounting's lookup tables and ship with the code. Accounting
lets the owner add rows to them in its admin UI, so the bot needs a way to learn a new colour or
material without a code change. Additions live in `<DATA_DIR>/extra_codes.yaml` (on the VPS, kept
across `intakebotctl update`) and are merged into the catalogue at start-up and on each add.

The importer matches by NAME, so an added row only imports if accounting has the same name. The bot
says so every time and marks added rows in the lists. Once a row is in config/codes.yaml it
overrides the added one (the added copy is then ignored).
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import yaml

from .catalog import Catalog, Code, Lookup

FILE_NAME = "extra_codes.yaml"
_KINDS = {"colors": "colour", "strap_types": "strap type"}


class ExtraError(ValueError):
    """A message for the user, never a crash."""


def _read(path: Path) -> dict:
    if not path.exists():
        return {"colors": [], "strap_types": []}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {k: [dict(r) for r in raw.get(k) or []] for k in _KINDS}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)
    os.replace(tmp, path)


def apply(catalog: Catalog, path: Path) -> None:
    """Merge the added rows into `catalog` in place (config rows win on a name or code clash)."""
    data = _read(path)
    for kind in _KINDS:
        base = [c for c in getattr(catalog, kind).items if not getattr(c, "added", False)]
        have = {k for c in base for k in (c.name.lower(), c.code.lower())}
        merged = list(base)
        for row in data[kind]:
            code = Code(name=str(row["name"]), code=str(row["code"]),
                        number=str(row["number"]) if row.get("number") is not None else None, added=True)
            if code.name.lower() in have or code.code.lower() in have:
                continue
            merged.append(code)
            have |= {code.name.lower(), code.code.lower()}
        setattr(catalog, kind, Lookup(merged))


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not 2 <= len(name) <= 30 or not re.fullmatch(r"[A-Za-z][A-Za-z .&/'-]*", name):
        raise ExtraError("The name must be 2–30 letters, e.g. Rhodium or Stainless St. Titanium. "
                         "Write it exactly as it is (or will be) in accounting.")
    return name


def add(catalog: Catalog, path: Path, kind: str, code: str, name: str, number: str | None = None) -> Code:
    """Add one colour / strap type; raises ExtraError with a user-facing reason."""
    word = _KINDS[kind]
    code, name = code.strip().upper(), _clean_name(name)
    want = r"[A-Z]{3}" if kind == "colors" else r"[A-Z]{2}"
    if not re.fullmatch(want, code):
        raise ExtraError(f"A {word} code is {'3' if kind == 'colors' else '2'} letters, e.g. "
                         f"{'RHD' if kind == 'colors' else 'TS'}.")
    table: Lookup = getattr(catalog, kind)
    if (hit := table.get(code)) or (hit := table.get(name)):
        raise ExtraError(f"Already there: {hit.code} — {hit.name}.")
    if kind == "colors":
        used = {c.number for c in table.items if c.number}
        if number is None:
            number = f"{max(int(n) for n in used if n.isdigit()) + 1:02d}"
        if not re.fullmatch(r"\d{2}", number):
            raise ExtraError("The colour number is 2 digits, e.g. 24.")
        if number in used:
            raise ExtraError(f"Colour number {number} is already used.")
    else:
        number = None
    data = _read(path)
    row = {"name": name, "code": code, **({"number": number} if number else {})}
    data[kind].append(row)
    _write(path, data)
    apply(catalog, path)
    return getattr(catalog, kind).get(code)


def remove(catalog: Catalog, path: Path, kind: str, key: str) -> Code:
    """Remove a row that was added from Telegram (never one from config/codes.yaml)."""
    hit = getattr(catalog, kind).get(key)
    if not hit:
        raise ExtraError(f"No {_KINDS[kind]} '{key}'.")
    if not getattr(hit, "added", False):
        raise ExtraError(f"{hit.code} — {hit.name} comes from the accounting tables; it can't be removed here.")
    data = _read(path)
    data[kind] = [r for r in data[kind] if str(r["code"]).lower() != hit.code.lower()]
    _write(path, data)
    apply(catalog, path)
    return hit


def listing(catalog: Catalog, kind: str) -> str:
    """HTML list: `CODE — Name`, added rows marked."""
    rows = []
    for c in getattr(catalog, kind).items:
        mark = " ➕" if getattr(c, "added", False) else ""
        num = f"  <i>#{c.number}</i>" if kind == "colors" and c.number else ""
        rows.append(f"<code>{c.code:<4}</code> {c.name}{num}{mark}")
    title = "🎨 Colours" if kind == "colors" else "⌚ Strap types"
    n_added = sum(getattr(c, "added", False) for c in getattr(catalog, kind).items)
    foot = (f"\n➕ = added in the bot ({n_added}); it only imports if accounting has the same name."
            if n_added else "")
    return f"<b>{title}</b> ({len(rows)})\n" + "\n".join(rows) + foot
