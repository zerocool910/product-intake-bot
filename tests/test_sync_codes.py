"""scripts/sync_codes.py: config/codes.yaml follows accounting's lookups export."""

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sync_codes", ROOT / "scripts" / "sync_codes.py")
sync = importlib.util.module_from_spec(spec)
sys.modules["sync_codes"] = sync
spec.loader.exec_module(sync)


def export(tmp_path, edit=None):
    """An accounting-style export equal to today's codes.yaml, then edited."""
    raw = yaml.safe_load((ROOT / "config" / "codes.yaml").read_text(encoding="utf-8"))
    data = {k: [dict(r) for r in raw[k]] for k in sync.SECTIONS}
    if edit:
        edit(data)
    f = tmp_path / "lookup-tables.yaml"
    f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return f


def codes_copy(tmp_path):
    c = tmp_path / "codes.yaml"
    shutil.copy(ROOT / "config" / "codes.yaml", c)
    return c


def run(tmp_path, f, codes, *extra):
    return sync.main(["--file", str(f), "--codes", str(codes), *extra])


def test_in_sync_is_ok_and_the_real_config_matches_its_own_export(tmp_path, capsys):
    assert run(tmp_path, export(tmp_path), codes_copy(tmp_path)) == 0
    assert "matches accounting" in capsys.readouterr().out


def test_drift_is_reported_and_exits_1_without_writing(tmp_path, capsys):
    def edit(d):
        d["colors"].append({"name": "Rhodium", "code": "RHD", "number": "24"})
        d["strap_types"] = [r for r in d["strap_types"] if r["code"] != "SO"]
        next(r for r in d["colors"] if r["code"] == "GLD")["code"] = "GLC"
    codes = codes_copy(tmp_path)
    before = codes.read_text(encoding="utf-8")
    assert run(tmp_path, export(tmp_path, edit), codes) == 1
    out = capsys.readouterr().out
    assert "colors: + name=Rhodium code=RHD number=24" in out
    assert "strap_types: - name=Sailcloth code=SO" in out
    assert "colors: ~ name=Gold code=GLD" in out and "--write" in out
    assert codes.read_text(encoding="utf-8") == before


def test_write_updates_the_four_sections_keeps_the_rest_and_is_idempotent(tmp_path, capsys):
    def edit(d):
        d["colors"].append({"name": "Rhodium", "code": "RHD", "number": "24"})
        d["index_types"].append({"name": "Dot", "code": "DOT"})
    f, codes = export(tmp_path, edit), codes_copy(tmp_path)
    original = codes.read_text(encoding="utf-8")
    assert run(tmp_path, f, codes, "--write") == 0
    text = codes.read_text(encoding="utf-8")
    new = yaml.safe_load(text)
    assert {"name": "Rhodium", "code": "RHD", "number": "24"} in new["colors"]
    assert {"name": "Dot", "code": "DOT"} in new["index_types"]
    assert new["cipher"] == yaml.safe_load(original)["cipher"]                 # untouched
    assert "# Attribute code tables" in text and "# number: 2-digit code" in text   # comments kept
    assert "# owner 2026-11-25" in text                                          # row comment kept
    capsys.readouterr()
    assert run(tmp_path, f, codes) == 0                                          # now in sync
    assert text == codes.read_text(encoding="utf-8")


def test_catalog_still_loads_after_a_sync(tmp_path):
    from intake_bot.catalog import Catalog
    f, codes = export(tmp_path, lambda d: d["colors"].append({"name": "Rhodium", "code": "RHD", "number": "24"})), codes_copy(tmp_path)
    assert run(tmp_path, f, codes, "--write") == 0
    shutil.copy(ROOT / "config" / "brands.yaml", tmp_path / "brands.yaml")
    cat = Catalog.load(tmp_path)
    assert cat.colors.get("RHD").number == "24" and cat.colors.get("Rhodium")


def test_a_broken_export_is_refused(tmp_path, capsys):
    codes = codes_copy(tmp_path)
    assert run(tmp_path, export(tmp_path, lambda d: d.update(colors=[])), codes, "--write") == 2
    assert "refusing to wipe" in capsys.readouterr().err
    dup = lambda d: d["colors"].append({"name": "White", "code": "XXX", "number": "30"})
    assert run(tmp_path, export(tmp_path, dup), codes, "--write") == 2
    nonum = lambda d: d["colors"].append({"name": "Rhodium", "code": "RHD"})
    assert run(tmp_path, export(tmp_path, nonum), codes, "--write") == 2
    assert yaml.safe_load(codes.read_text(encoding="utf-8")) == yaml.safe_load((ROOT / "config" / "codes.yaml").read_text(encoding="utf-8"))


def test_api_mode_needs_settings_and_never_prints_the_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ACCOUNTING_API_URL", "")
    monkeypatch.setenv("ACCOUNTING_API_TOKEN", "")
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    assert sync.main(["--api", "--codes", str(codes_copy(tmp_path))]) == 2
    assert "not set" in capsys.readouterr().err

    import httpx
    monkeypatch.setenv("ACCOUNTING_API_URL", "https://acc.example")
    monkeypatch.setenv("ACCOUNTING_API_TOKEN", "s3cret-token")
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen.update(url=url, auth=headers["Authorization"])
        raw = yaml.safe_load((ROOT / "config" / "codes.yaml").read_text(encoding="utf-8"))
        return httpx.Response(200, json={k: raw[k] for k in sync.SECTIONS}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    assert sync.main(["--api", "--codes", str(codes_copy(tmp_path))]) == 0
    assert seen == {"url": "https://acc.example/api/intake/lookups", "auth": "Bearer s3cret-token"}
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("boom")))
    assert sync.main(["--api", "--codes", str(codes_copy(tmp_path))]) == 2
    err = capsys.readouterr().err
    assert "couldn't read" in err and "s3cret-token" not in err


def test_unreadable_env_file_is_a_clear_message_not_a_traceback(tmp_path, monkeypatch, capsys):
    def deny(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr("dotenv.load_dotenv", deny)
    monkeypatch.setenv("ACCOUNTING_API_URL", "")
    assert sync.main(["--api", "--codes", str(codes_copy(tmp_path))]) == 2
    err = capsys.readouterr().err
    assert "can't read" in err and "Permission denied" in err and "--file" in err
