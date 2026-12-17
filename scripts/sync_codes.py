"""Sync config/codes.yaml (strap types, colors, index types, genders) from accounting.

The accounting DB is the source of truth (rows added in its admin UI). Accounting exports them two ways:

    python scripts/sync_codes.py --api            # GET {ACCOUNTING_API_URL}/api/intake/lookups (token from .env)
    python scripts/sync_codes.py --file /path/to/globaltimecollection-accounting/docs/lookup-tables.yaml

Default is a dry run: prints what differs and exits 1 if config/codes.yaml has drifted (so it also works as a
check). Add --write to rewrite those four sections in place. Everything else in codes.yaml (comments, the
cipher) is kept; a trailing "# comment" on a row is kept for rows that still exist. Rows added from Telegram
(/addcolor, /addstrap) live in DATA_DIR/extra_codes.yaml and drop out of the "➕ added" list by themselves once
their name is in codes.yaml. Brands are not covered by the endpoint; they stay on check_accounting_seeders.py.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
CODES = ROOT / "config" / "codes.yaml"
SECTIONS = ("genders", "strap_types", "colors", "index_types")


class SyncError(Exception):
    pass


def fetch_api() -> dict:
    import os

    import httpx
    from dotenv import load_dotenv

    try:
        load_dotenv(ROOT / ".env")
    except OSError as e:   # .env is private to the service user on the VPS
        raise SyncError(f"can't read {ROOT / '.env'} ({e.strerror}); run it as the user that owns .env "
                        f"(e.g. sudo -u <service user> …) or use --file instead") from None
    url, token = os.environ.get("ACCOUNTING_API_URL", "").strip(), os.environ.get("ACCOUNTING_API_TOKEN", "").strip()
    if not url or not token:
        raise SyncError("ACCOUNTING_API_URL / ACCOUNTING_API_TOKEN are not set (.env)")
    try:
        r = httpx.get(f"{url.rstrip('/')}/api/intake/lookups", timeout=15,
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:  # the message carries the URL, never the token
        raise SyncError(f"couldn't read the lookups endpoint: {e}") from None


def fetch_file(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def normalise(data: dict) -> dict[str, list[dict]]:
    """Validated {section: [{name, code[, number]}]}; refuses anything that looks like a broken export."""
    out: dict[str, list[dict]] = {}
    for sec in SECTIONS:
        rows = data.get(sec)
        if not rows:
            raise SyncError(f"the source has no '{sec}' rows; refusing to wipe them from codes.yaml")
        clean, names, codes = [], set(), set()
        for r in rows:
            name, code = str(r["name"]).strip(), str(r["code"]).strip()
            row = {"name": name, "code": code}
            if sec == "colors":
                if r.get("number") in (None, ""):
                    raise SyncError(f"colour {name!r} has no number")
                row["number"] = str(r["number"]).zfill(2)
            if name.lower() in names or code.lower() in codes:
                raise SyncError(f"{sec}: duplicate name or code at {name!r} / {code!r}")
            names.add(name.lower()), codes.add(code.lower())
            clean.append(row)
        out[sec] = clean
    return out


def current(text: str) -> dict[str, list[dict]]:
    raw = yaml.safe_load(text)
    return {sec: [{k: str(v) for k, v in r.items()} for r in raw[sec]] for sec in SECTIONS}


def diff(old: dict[str, list[dict]], new: dict[str, list[dict]]) -> list[str]:
    lines = []
    for sec in SECTIONS:
        o, n = {r["name"]: r for r in old[sec]}, {r["name"]: r for r in new[sec]}
        for name in n.keys() - o.keys():
            lines.append(f"{sec}: + {_fmt(n[name])}")
        for name in o.keys() - n.keys():
            lines.append(f"{sec}: - {_fmt(o[name])}   (not in accounting any more)")
        for name in n.keys() & o.keys():
            if n[name] != o[name]:
                lines.append(f"{sec}: ~ {_fmt(o[name])}  ->  {_fmt(n[name])}")
        if [r["name"] for r in old[sec] if r["name"] in n] != [r["name"] for r in new[sec] if r["name"] in o]:
            lines.append(f"{sec}: order differs")
    return lines


def _fmt(r: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in r.items())


def _row_line(r: dict, comment: str = "") -> str:
    num = f', number: "{r["number"]}"' if "number" in r else ""
    return f"  - {{name: {r['name']}, code: {r['code']}{num}}}" + (f"   {comment}" if comment else "")


def rewrite(text: str, new: dict[str, list[dict]]) -> str:
    """Replace the row list of each section, keeping everything else and per-row trailing comments."""
    for sec in SECTIONS:
        m = re.search(rf"^{sec}:\n((?:[ \t]+-.*\n?)+)", text, re.M)
        if not m:
            raise SyncError(f"couldn't find the '{sec}:' list in codes.yaml")
        comments = {}
        for line in m.group(1).splitlines():
            n = re.search(r"name:\s*([^,}]+)", line)
            c = re.search(r"\}\s*(#.*)$", line)
            if n and c:
                comments[n.group(1).strip()] = c.group(1)
        block = "\n".join(_row_line(r, comments.get(r["name"], "")) for r in new[sec]) + "\n"
        text = text[:m.start(1)] + block + text[m.end(1):]
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--api", action="store_true", help="read GET /api/intake/lookups")
    src.add_argument("--file", type=Path, help="accounting's docs/lookup-tables.yaml")
    ap.add_argument("--write", action="store_true", help="rewrite config/codes.yaml (default: dry run)")
    ap.add_argument("--codes", type=Path, default=CODES, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        new = normalise(fetch_api() if a.api else fetch_file(a.file))
        text = a.codes.read_text(encoding="utf-8")
        changes = diff(current(text), new)
        if not changes:
            print("OK — config/codes.yaml matches accounting "
                  f"({', '.join(f'{len(new[s])} {s}' for s in SECTIONS)}).")
            return 0
        print("\n".join(changes))
        if not a.write:
            print("\nDrifted. Run again with --write to update config/codes.yaml.")
            return 1
        out = rewrite(text, new)
        assert not diff(current(out), new), "rewrite did not reproduce the source"
        a.codes.write_text(out, encoding="utf-8")
        print(f"\nUpdated {a.codes.name}. Run python -m pytest, then commit.")
        return 0
    except (SyncError, KeyError, TypeError, yaml.YAMLError) as e:
        print(f"sync_codes: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
