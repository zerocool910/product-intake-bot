"""Barcodes: decoding, typed values, Claude's digits only with a valid check digit,
and the barcode column written at End intake."""

import io

import pytest

import intake_bot.bot as botmod
from intake_bot.barcode import choose, clean, from_text, gtin_ok, looks_mistyped, scan
from intake_bot.caption import parse_caption
from intake_bot.catalog import Catalog
from intake_bot.group import quick_change
from intake_bot.item import ItemFields
from intake_bot.sheet import HEADER
from tests.test_group_bot import FIVE, Msg, last, make_bot, run, upd
from tests.test_revoke import seiko

EAN = "4901234567894"     # valid EAN-13
EAN2 = "4954628422318"    # valid EAN-13
BAD = "4901234567895"     # wrong check digit


def test_check_digit_and_cleaning():
    assert gtin_ok(EAN) and gtin_ok("96385074") and gtin_ok("036000291452") and not gtin_ok(BAD)
    assert clean("4 901234-567894") == EAN and clean("abc12345") == "ABC12345" and clean("12") is None
    assert looks_mistyped(BAD) and not looks_mistyped(EAN) and not looks_mistyped("123456")


def test_caption_barcode_is_not_read_as_price_or_sku():
    f = parse_caption(Catalog.load(), f"Seiko 1.250.000 sku SRPD53K1 barcode {EAN} G ss silver bd silver")
    assert (f.barcode, f.manufacturer_sku, f.supplied_price, f.gender, f.strap_color) == \
        (EAN, "SRPD53K1", 1_250_000, "Gents", "Silver")
    assert parse_caption(Catalog.load(), "Seiko 1.250.000 sku SRPD53K1").barcode is None
    assert from_text("bc: 4 901234 567894")[0] == EAN


def test_quick_change_sets_barcode_alone_or_with_others():
    assert quick_change(f"barcode {EAN}") == {"barcode": EAN}
    assert quick_change(f"bc {EAN} L") == {"barcode": EAN, "gender": "Ladies"}


def test_choose_prefers_the_decoder_and_checks_claudes_digits():
    assert choose([EAN], "") == (EAN, False, None)
    assert choose([], EAN) == (EAN, True, None)                    # read by eye: ❓
    assert choose([], BAD) == (None, False, None)                  # misread digit: blank, not guessed
    code, _, note = choose([EAN, EAN2], EAN)
    assert code is None and EAN2 in note


def test_decodes_a_photographed_ean13():
    zxingcpp = pytest.importorskip("zxingcpp")
    Image = pytest.importorskip("PIL.Image")
    numpy = pytest.importorskip("numpy")  # only to turn zxing's test image into a PIL one
    bars = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(EAN, zxingcpp.BarcodeFormat.EAN13), scale=3)
    photo = Image.new("RGB", (1280, 960), "white")
    photo.paste(Image.fromarray(numpy.array(bars)).convert("RGB").rotate(90, expand=True), (700, 300))
    buf = io.BytesIO()
    photo.save(buf, "JPEG", quality=70)
    assert scan([buf.getvalue(), b"not an image"]) == [EAN]


def test_single_item_barcode_shown_and_written_at_end(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [EAN])
    bot, st, sheet = make_bot(tmp_path, seiko())
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    assert f"Barcode: {EAN}" in last()[0]
    run(bot.text(upd(Msg(f"barcode {EAN2}")), None))               # staff override, no Claude call
    item = st.latest_pending(1, 2)
    assert item.fields.barcode == EAN2 and f"Barcode: {EAN2}" in last()[0]
    run(bot.button(_press(f"confirm:{item.id}"), None))
    assert sheet.current().get_all_records() == []                 # staged only
    run(bot.text(upd(Msg("⏹ End intake")), None))
    rows = sheet.current().get_all_records()
    assert HEADER[-3:] == ["barcode", "bezel_color", "index_color"] and rows[0]["barcode"] == EAN2


def test_no_barcode_stays_blank(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [])
    bot, st, sheet = make_bot(tmp_path, seiko())
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    assert "Barcode: — (none found" in last()[0]
    run(bot.button(_press(f"confirm:{st.latest_pending(1, 2).id}"), None))
    run(bot.text(upd(Msg("⏹ End intake")), None))
    assert sheet.current().get_all_records()[0]["barcode"] == ""


def test_group_keeps_only_checked_codes_and_lists_unplaced_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [EAN, EAN2])
    items = [f.model_copy() for f in FIVE]
    items[1] = items[1].model_copy(update={"barcode": EAN})        # Claude placed it; decoder confirms
    items[2] = items[2].model_copy(update={"barcode": BAD})        # misread: dropped
    bot, st, sheet = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="Ac 5014 2.000.000 L 5 pcs", photo=True)), None))
    group_items = sorted(st.session_items(st.active_session(1, 2).id), key=lambda i: i.position)
    assert [i.fields.barcode for i in group_items] == [None, EAN, None, None, None]
    assert "barcode" not in group_items[1].fields.uncertain
    assert f"2 barcode {EAN2}" in last()[0]
    run(bot.text(upd(Msg(f"3 barcode {EAN2}")), None))
    assert st.get(group_items[2].id).fields.barcode == EAN2


def _press(data):
    from types import SimpleNamespace as NS
    from tests.test_group_bot import USER
    m = Msg()

    async def ans(*a, **k):
        pass
    return NS(callback_query=NS(data=data, answer=ans, edit_message_reply_markup=m._noop, message=m),
              effective_user=USER, effective_message=m)


def test_correction_schema_keeps_the_barcode():
    from intake_bot.vision import CorrectionFields
    f = ItemFields(brand="Seiko", barcode=EAN)
    assert CorrectionFields.from_item(f).to_item().barcode == EAN


def test_barcode_is_an_import_column_and_kept_last():
    from intake_bot.item import LEGEND
    assert HEADER[-3:] == ["barcode", "bezel_color", "index_color"] and LEGEND["barcode"][3] is True


def test_master_reads_barcode_and_cost(monkeypatch):
    import httpx
    from intake_bot.master import ProductMaster
    seen = {}

    def get(url, params, headers, timeout):
        seen.update(params)
        return httpx.Response(200, json={"products": [{"sku": "A1", "name": "n", "stock_quantity": 2,
                                                       "barcode": EAN, "average_cost": "453150.00"}]},
                              request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", get)
    p = ProductMaster("https://acc.example", "t").by_barcode(EAN)[0]
    assert seen == {"barcode": EAN} and (p.barcode, p.average_cost) == (EAN, 453150.0)


def _master(by_barcode):
    from types import SimpleNamespace as NS
    from intake_bot.master import Product
    return NS(by_prefix=lambda p: [], by_barcode=lambda c: [Product(s, stock_quantity=1) for s in by_barcode])


def test_warns_when_barcode_is_on_another_sku(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [EAN])
    bot, st, sheet = make_bot(tmp_path, seiko(), master=_master(["SRPX11K1"]))
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    assert f"Barcode {EAN} is already on SRPX11K1" in last()[0]
    bot2, st2, _ = make_bot(tmp_path / "b", seiko(), master=_master(["SRPD53K1"]))
    run(bot2.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    assert "is already on" not in last()[0]


def test_cek_by_barcode(tmp_path):
    bot, st, sheet = make_bot(tmp_path, seiko(), master=_master(["SRPD53K1"]))
    run(bot.text(upd(Msg(f"cek {EAN}")), None))
    assert f"Barcode {EAN}" in last()[0] and "SRPD53K1" in last()[0]


def test_rec_barcode_keyword_is_taken_out_of_the_caption():
    from intake_bot.barcode import take_rec
    assert take_rec("AC 9205BF semua warna 1.750.000 L (rec barcode)") == (True, "AC 9205BF semua warna 1.750.000 L")
    assert take_rec("rec barcode ss silver bd silver") == (True, "ss silver bd silver")   # not read as a typed code
    assert take_rec("Seiko 1.250.000 REC BC") == (True, "Seiko 1.250.000")
    assert take_rec("Seiko 1.250.000 barcode 4901234567894") == (False, "Seiko 1.250.000 barcode 4901234567894")
    assert take_rec(None) == (False, None)


def test_rec_barcode_in_group_assigns_left_to_right_when_counts_match(tmp_path, monkeypatch):
    codes = ["ACF9205BFRRGPN2", "ACF9205BFRRGBO2", "ACF9205BFRRGDN2", "ACF9205BFRGRBA2"]   # QR labels, pink..black
    calls = []
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: calls.append(rec) or codes)
    bot, st, sheet = make_bot(tmp_path, [f.model_copy() for f in FIVE[:4]])
    run(bot.photo(upd(Msg(caption="AC 9205BF semua warna 1.750.000 L (rec barcode)", photo=True)), None))
    assert calls == [True]                                                  # "rec barcode" = the thorough scan
    group = sorted(st.session_items(st.active_session(1, 2).id), key=lambda i: i.position)
    assert [i.fields.barcode for i in group] == codes
    assert all("barcode" in i.fields.uncertain for i in group)             # a position guess: shown with ❓
    assert "assigned in reading order" in last()[0] and "▮ACF9205BFRRGPN2" in last()[0]
    assert "rec" not in (group[0].fields.notes or "").lower()
    run(bot.text(upd(Msg("2 barcode ACF9205BFRRGB02")), None))
    assert st.get(group[1].id).fields.barcode == "ACF9205BFRRGB02" and "barcode" not in st.get(group[1].id).fields.uncertain


def test_rec_barcode_nothing_found_or_count_mismatch_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [])
    bot, st, sheet = make_bot(tmp_path, [f.model_copy() for f in FIVE])
    run(bot.photo(upd(Msg(caption="Ac 5014 semua warna 2.000.000 L 5 pcs (rec barcode)", photo=True)), None))
    assert "barcode: none found in the photo" in last()[0]
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [EAN, EAN2])
    bot, st, sheet = make_bot(tmp_path / "b", [f.model_copy() for f in FIVE])
    run(bot.photo(upd(Msg(caption="Ac 5014 semua warna 2.000.000 L 5 pcs (rec barcode)", photo=True)), None))
    assert "found 2 for 5 watches" in last()[0]


def test_rec_barcode_single_item(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [])
    bot, st, sheet = make_bot(tmp_path, seiko())
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G (rec barcode)", photo=True)), None))
    assert "none found in the photo, send a closer photo" in last()[0]
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: [EAN])
    bot, st, sheet = make_bot(tmp_path / "b", seiko())
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G (rec barcode)", photo=True)), None))
    assert f"Barcode: {EAN}" in last()[0] and "none found" not in last()[0]


def test_qr_label_with_a_product_code_is_read_but_a_url_qr_is_not():
    zxingcpp = pytest.importorskip("zxingcpp")
    Image = pytest.importorskip("PIL.Image")
    numpy = pytest.importorskip("numpy")
    photo = Image.new("L", (1200, 600), 255)
    for x, text in ((100, "ACF9205BFRRGPN2"), (600, "https://example.com/warranty")):
        qr = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode), scale=4)
        photo.paste(Image.fromarray(numpy.array(qr)).convert("L"), (x, 100))
    buf = io.BytesIO()
    photo.save(buf, "JPEG", quality=80)
    assert scan([buf.getvalue()]) == ["ACF9205BFRRGPN2"]
    assert scan([buf.getvalue()], thorough=True) == ["ACF9205BFRRGPN2"]


def test_thorough_scan_lists_labels_left_to_right():
    zxingcpp = pytest.importorskip("zxingcpp")
    Image = pytest.importorskip("PIL.Image")
    numpy = pytest.importorskip("numpy")
    photo = Image.new("L", (2000, 900), 255)
    labels = ["ACF9205BFRRGPN2", "ACF9205BFRRGBO2", "ACF9205BFRRGDN2", "ACF9205BFRGRBA2"]
    for x, text in zip((1500, 100, 600, 1000), labels):          # painted out of order
        qr = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode), scale=3)
        photo.paste(Image.fromarray(numpy.array(qr)).convert("L"), (x, 300))
    buf = io.BytesIO()
    photo.save(buf, "JPEG", quality=75)
    assert scan([buf.getvalue()], thorough=True) == [labels[1], labels[2], labels[3], labels[0]]


def test_reading_order_row_stack_and_grid():
    from intake_bot.barcode import reading_order
    row = [("C", 0.76, 0.56), ("A", 0.15, 0.59), ("B", 0.33, 0.58)]
    assert [c for c, *_ in reading_order(row)] == ["A", "B", "C"]                 # a row: left to right
    stack = [("D", 0.37, 0.81), ("B", 0.40, 0.30), ("A", 0.39, 0.15), ("C", 0.36, 0.52)]
    assert [c for c, *_ in reading_order(stack)] == ["A", "B", "C", "D"]          # a stack: top to bottom
    grid = [("D", 0.8, 0.8), ("B", 0.8, 0.2), ("C", 0.2, 0.82), ("A", 0.2, 0.18)]
    assert [c for c, *_ in reading_order(grid)] == ["A", "B", "C", "D"]           # a grid: row by row


def test_assign_by_position_uses_where_each_watch_is():
    from intake_bot.barcode import assign_by_position
    labels = [("PN2", 0.39, 0.15), ("BO2", 0.40, 0.30), ("DN2", 0.36, 0.52), ("BA2", 0.37, 0.81)]
    centres = [(0.3, 0.12), (0.35, 0.31), (0.33, 0.55), (0.28, 0.80)]             # the watches, top to bottom
    assert assign_by_position(labels, centres) == ["PN2", "BO2", "DN2", "BA2"]
    assert assign_by_position(labels, list(reversed(centres))) == ["BA2", "DN2", "BO2", "PN2"]
    assert assign_by_position(labels, centres[:3] + [None]) is None
    assert assign_by_position(labels[:3], centres) is None                        # count differs: no guess


def test_stacked_watches_get_their_own_labels_by_position(tmp_path, monkeypatch):
    from intake_bot.barcode import Scanned
    labels = [("ACF9205BFRRGPN2", 0.39, 0.15), ("ACF9205BFRRGBO2", 0.40, 0.30),
              ("ACF9205BFRRGDN2", 0.36, 0.52), ("ACF9205BFRGRBA2", 0.37, 0.81)]
    # Claude numbered the stack in a different order than top to bottom: position still wins.
    centres = [(0.3, 0.80), (0.3, 0.12), (0.3, 0.55), (0.3, 0.31)]
    items = [f.model_copy(update={"photo_x": x, "photo_y": y}) for f, (x, y) in zip(FIVE[:4], centres)]
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: Scanned([c for c, *_ in labels], labels))
    bot, st, sheet = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="AC 9205BF semua warna 1.750.000 L (rec barcode)", photo=True)), None))
    group = sorted(st.session_items(st.active_session(1, 2).id), key=lambda i: i.position)
    assert [i.fields.barcode for i in group] == ["ACF9205BFRGRBA2", "ACF9205BFRRGPN2", "ACF9205BFRRGDN2",
                                                 "ACF9205BFRRGBO2"]
    assert "matched to the nearest watch" in last()[0]


def test_scan_orders_a_vertical_stack_top_to_bottom():
    zxingcpp = pytest.importorskip("zxingcpp")
    Image = pytest.importorskip("PIL.Image")
    numpy = pytest.importorskip("numpy")
    photo = Image.new("L", (900, 1800), 255)
    labels = ["ACF9205BFRRGPN2", "ACF9205BFRRGBO2", "ACF9205BFRRGDN2", "ACF9205BFRGRBA2"]
    for y, text in zip((1300, 100, 700, 400), labels):           # painted out of order
        qr = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode), scale=4)
        photo.paste(Image.fromarray(numpy.array(qr)).convert("L"), (300, y))
    buf = io.BytesIO()
    photo.save(buf, "JPEG", quality=80)
    got = scan([buf.getvalue()], thorough=True)
    assert list(got) == [labels[1], labels[3], labels[2], labels[0]] and len(got.points) == 4


def test_vision_reads_item_centres_without_nullables():
    import json
    from intake_bot.vision import PhotoBatch, SeenItem, Vision
    assert "anyOf" not in json.dumps(PhotoBatch.model_json_schema())
    batch = PhotoBatch(brand="Alexandre Christie", count=2, count_sure=True, notes="", items=[
        SeenItem(position=2, x=0.3, y=0.8, type="watch", strap_type="", strap_color="", case_color="", dial_color="",
                 index_type="", diameter_mm=0, manufacturer_sku="", barcode_digits="", uncertain=[], notes=""),
        SeenItem(position=1, x=0, y=0, type="watch", strap_type="", strap_color="", case_color="", dial_color="",
                 index_type="", diameter_mm=0, manufacturer_sku="", barcode_digits="", uncertain=[], notes="")])
    v = Vision.__new__(Vision)
    v._parse = lambda *a, **k: batch
    res = v.propose_items([(b"x", "image/jpeg")], None)
    assert [(f.photo_x, f.photo_y) for f in res.items] == [(None, None), (0.3, 0.8)]   # 0 = unknown
