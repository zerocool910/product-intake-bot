"""Sales: typed and receipt sales, product matching, cost, gross profit, the Sales/Profit tabs, laba."""

from datetime import date
from types import SimpleNamespace as NS

from intake_bot.catalog import Catalog
from intake_bot.master import Product
from intake_bot.sales import (COST_ACCOUNTING, COST_CIPHER, COST_INTAKE, COST_TYPED, SalesConfig, SaleLine,
                              apply_correction, cost_from_cipher, fill_cost, from_receipt, parse_profit_query,
                              parse_sale, resolve_line, totals, to_rows)
from intake_bot.vision import PaymentRead, ReceiptLineRead, ReceiptRead
from tests.test_group_bot import Msg, USER, last, make_bot, run, upd
from tests.test_revoke import seiko

C = Catalog.load()
CFG = SalesConfig.load()
TODAY = date(2026, 11, 25)       # make_bot's FakeSheet day

AC2682 = [Product("AC2682MS20C20L", "AC 2682 MS RSG Bd RSG. L - DTMO", 2),
          Product("AC2682MS20C20Ldi01", "AC 2682 MS RSG Bd RSG diWHT. L - DTMO", 1),
          Product("AC2682SS18C18Ldi11", "AC 2682 SS SIL Bd SIL diBLK. L - DTMO", 1)]
SEIKO = [Product("SRPD53K1", "Seiko SRPD53K1 SS SIL Bd SIL. G - BUMO", 3, barcode="4901234567894")]


def by_prefix(prefix):
    return [p for p in AC2682 + SEIKO if p.sku.upper().startswith(prefix.upper())]


def by_barcode(code):
    return [p for p in AC2682 + SEIKO if p.barcode == code]


# ---------- parsing ----------

def test_typed_sale_one_line():
    s = parse_sale(CFG, "jual SRPD53K1 1.850.000 qris", TODAY)
    assert [(l.text, l.qty, l.unit_price) for l in s.lines] == [("SRPD53K1", 1, 1_850_000)]
    assert [(p.method, p.amount) for p in s.payments] == [("QRIS", 1_850_000)]
    assert (s.sold_on, s.channel, s.category) == ("2026-11-25", "Outlet Toko", "Retail")


def test_typed_sale_several_lines_split_payment_customer():
    s = parse_sale(CFG, "jual SRPD53K1 1.850.000\nAC 1044 rose gold 1.180.000\nqris 2.000.000 + cash 1.030.000\n"
                        "Budi 0812-3456-7890", TODAY)
    assert [(l.text, l.unit_price) for l in s.lines] == [("SRPD53K1", 1_850_000), ("AC 1044 rose gold", 1_180_000)]
    assert [(p.method, p.amount) for p in s.payments] == [("QRIS", 2_000_000), ("Cash", 1_030_000)]
    assert (s.customer, s.phone) == ("Budi", "081234567890")


def test_typed_sale_qty_channel_category_date_barcode_default_payment():
    s = parse_sale(CFG, "jual AC1007SS02C02G x2 900.000 shopee id reseller tgl 20", TODAY)
    assert (s.lines[0].qty, s.lines[0].unit_price, s.channel, s.category, s.sold_on) == \
        (2, 900_000, "Shopee Indonesia", "Wholesale", "2026-11-20")
    assert s.payments[0].method == "Cash" and s.payments[0].default and s.payments[0].amount == 1_800_000
    s = parse_sale(CFG, "jual 4901234567894 1.200.000", TODAY)
    assert (s.lines[0].barcode, s.lines[0].unit_price) == ("4901234567894", 1_200_000)
    assert parse_sale(CFG, "jual SRPD53K1 1.850.000 tgl 30", TODAY).sold_on == "2026-10-30"   # day not reached yet


def test_payments_must_add_up():
    s = parse_sale(CFG, "jual SRPD53K1 1.850.000 / qris 1.000.000 + cash 500.000", TODAY)
    assert any("Payments add up to Rp1,500,000" in p for p in s.problems())


# ---------- products ----------

def test_receipt_name_with_dial_finds_the_described_variant():
    line = resolve_line(C, SaleLine(text="AC 2682 MS ROSE GOLD Bd ROSE GOLD Dial WHT. L - DTMO",
                                    unit_price=1_000_000), by_prefix)
    assert (line.sku, line.cipher, line.brand, line.verified, line.stock) == \
        ("AC2682MS20C20Ldi01", "DTMO", "Alexandre Christie", True, 1)


def test_model_and_colour_narrow_or_ask():
    assert resolve_line(C, SaleLine(text="AC 2682 silver"), by_prefix).sku == "AC2682SS18C18Ldi11"
    assert resolve_line(C, SaleLine(text="AC 2682 rose gold"), by_prefix).options == \
        ["AC2682MS20C20L", "AC2682MS20C20Ldi01"]
    plain = resolve_line(C, SaleLine(text="AC 2682 MS ROSE GOLD Bd ROSE GOLD L"), by_prefix)
    assert plain.sku == "AC2682MS20C20L"                      # no dial: the product without descriptor


def test_sku_barcode_and_no_accounting():
    assert resolve_line(C, SaleLine(text="SRPD53K1"), by_prefix).sku == "SRPD53K1"
    assert resolve_line(C, SaleLine(text="4901234567894", barcode="4901234567894"), by_prefix,
                        by_barcode).sku == "SRPD53K1"
    offline = resolve_line(C, SaleLine(text="AC 2682 MS ROSE GOLD Bd ROSE GOLD Dial WHT. L"), None)
    assert (offline.sku, offline.verified) == ("AC2682MS20C20Ldi01", False)
    assert resolve_line(C, SaleLine(text="XYZ999"), by_prefix).note == "not in accounting"


# ---------- cost ----------

def test_cost_from_tag_cipher_by_brand_rule():
    assert cost_from_cipher(C, "Alexandre Christie", "DTMO") == 643_950     # 1,350,000 × 0.53 × 0.90
    assert cost_from_cipher(C, "Bonia", "AOO") == 266_667                     # 400,000 ÷ 1.5
    assert cost_from_cipher(C, "Police", "AOO") is None                       # SALE brand: no formula


def test_cost_priority_accounting_then_intake_then_cipher_typed_wins():
    line = SaleLine(text="x", unit_price=1_000_000, brand="Alexandre Christie", cipher="DTMO")
    assert (fill_cost(C, line, None).cost, fill_cost(C, line, None).cost_source) == (643_950, COST_CIPHER)
    assert fill_cost(C, line, 600_000).cost_source == COST_INTAKE
    acc = line.model_copy(update={"cost": 610_000, "cost_source": COST_ACCOUNTING})
    assert fill_cost(C, acc, 600_000).cost == 610_000
    typed = line.model_copy(update={"cost": 500_000, "cost_source": COST_TYPED})
    assert fill_cost(C, typed, 600_000).cost == 500_000
    found = resolve_line(C, SaleLine(text="SRPD53K1"),
                         lambda p: [Product("SRPD53K1", "Seiko SRPD53K1", 1, average_cost=900_000)])
    assert (found.cost, found.cost_source) == (900_000, COST_ACCOUNTING)


def test_gross_profit_rows_and_totals():
    s = parse_sale(CFG, "jual SRPD53K1 1.850.000 x2\nXYZ 500.000", TODAY)
    s.lines[0].cost, s.lines[0].cost_source = 1_000_000, COST_INTAKE
    rows = to_rows(s, "Ani (2)", "t")
    assert (rows[0]["gross_profit"], rows[0]["gp_per_pc"], rows[0]["margin_pct"]) == (1_700_000, 850_000, 45.9)
    assert rows[1]["gross_profit"] == "" and rows[1]["unit_cost"] == ""
    t = totals(rows)
    assert (t.sales, t.pcs, t.revenue, t.gross_profit, t.pcs_no_cost) == (1, 3, 4_200_000, 1_700_000, 1)
    assert round(t.margin, 1) == 45.9          # margin only over the pieces with a cost


# ---------- receipt ----------

RECEIPT = ReceiptRead(
    is_receipt=True, store="TOKO GLOBAL TIME", receipt_no="2026082900001", date="2026-08-29", time="16:17",
    customer="Bu Titi CGT20260829", cashier="LIBER",
    lines=[ReceiptLineRead(name="AC 2682 MS ROSE GOLD Bd ROSE GOLD Dial WHT. L - DTMO", qty=1,
                           unit_price=1_000_000, line_total=1_000_000)],
    subtotal=1_000_000, discount=0, grand_total=1_000_000, payments=[PaymentRead(method="Tunai", amount=1_000_000)],
    handwritten="2682 DTMO; 29.320", notes="Cetak Ulang: reprint")


def test_from_receipt_like_the_photo():
    s = from_receipt(CFG, RECEIPT, date(2026, 12, 1))
    assert (s.sold_on, s.sold_at, s.receipt_no, s.channel, s.customer, s.cashier) == \
        ("2026-08-29", "16:17", "2026082900001", "Outlet Toko", "Bu Titi CGT20260829", "LIBER")
    assert [(p.method, p.amount) for p in s.payments] == [("Cash", 1_000_000)] and s.id.startswith("S20260829-")
    assert "handwritten: 2682 DTMO; 29.320" in s.notes and not s.problems()[1:]


def test_receipt_discount_is_spread_over_items():
    read = RECEIPT.model_copy(update={"lines": [
        ReceiptLineRead(name="A1", qty=1, unit_price=1_000_000, line_total=1_000_000),
        ReceiptLineRead(name="B2", qty=2, unit_price=500_000, line_total=1_000_000)],
        "subtotal": 2_000_000, "discount": 200_000, "grand_total": 1_800_000,
        "payments": [PaymentRead(method="QRIS", amount=1_800_000)]})
    s = from_receipt(CFG, read, date(2026, 12, 1))
    assert [l.unit_price for l in s.lines] == [900_000, 450_000] and s.total == 1_800_000


# ---------- corrections ----------

def test_corrections():
    s = parse_sale(CFG, "jual SRPD53K1 1.850.000\nAC 2682 silver 1jt", TODAY)
    assert apply_correction(CFG, s, "1 1.800.000", TODAY)[0] == ["item 1 price Rp1,800,000"]
    assert apply_correction(CFG, s, "2 x2", TODAY)[0] == ["item 2 qty 2"]
    assert s.payments[0].amount == 3_800_000                      # default payment follows the total
    assert apply_correction(CFG, s, "2 cost 450.000", TODAY)[0] == ["item 2 cost Rp450,000"]
    changed, relook = apply_correction(CFG, s, "1 SRPD55K1", TODAY)
    assert relook == {1} and s.lines[0].text == "SRPD55K1"
    assert apply_correction(CFG, s, "qris", TODAY)[0] == ["payment"] and s.payments[0].method == "QRIS"
    assert apply_correction(CFG, s, "shopee my tgl 20", TODAY)[0] == ["date 2026-11-20", "Shopee Malaysia"]
    assert apply_correction(CFG, s, "hapus 2", TODAY)[0] == ["item 2 removed"] and len(s.lines) == 1
    assert apply_correction(CFG, s, "tambah AC 1044 1.180.000", TODAY)[1] == {2}
    assert apply_correction(CFG, s, "bagus sekali", TODAY) is None


def test_profit_queries():
    t = date(2026, 12, 1)
    assert parse_profit_query("laba", t) == ("day", "2026-12-01")
    assert parse_profit_query("laba kemarin", t) == ("day", "2026-11-30")
    assert parse_profit_query("laba bulan ini", t) == ("month", "2026-12")
    assert parse_profit_query("laba nov", t) == ("month", "2026-11")
    assert parse_profit_query("laba 29/8", t) == ("day", "2026-08-29")
    assert parse_profit_query("labamu", t) is None


# ---------- through the bot ----------

def master():
    return NS(by_prefix=by_prefix, by_barcode=by_barcode)


def press(bot, data):
    m = Msg()

    async def ans(*a, **k):
        pass
    run(bot.button(NS(callback_query=NS(data=data, answer=ans, edit_message_reply_markup=m._noop, message=m),
                      effective_user=USER, effective_message=m), None))


def test_typed_sale_saved_to_sales_tab_with_profit_and_laba(tmp_path):
    bot, st, sheet = make_bot(tmp_path, seiko(), master=master())
    run(bot.text(upd(Msg("jual AC 2682 MS ROSE GOLD Bd ROSE GOLD Dial WHT. L - DTMO 1.000.000 cust Bu Titi")), None))
    text, keys = last()
    assert "AC2682MS20C20Ldi01" in text and "cost Rp643,950 (tag cipher (est.))" in text
    assert "GP Rp356,050/pc (35.6%)" in text and keys[0] == "✅ Save"
    sale = bot.sales_store.latest_pending(1, 2)
    press(bot, f"sl:save:{sale.id}")
    assert "saved to Sales 2026-11" in last()[0] and "GP Rp356,050" in last()[0]
    rows = sheet.book.tabs["Sales 2026-11"].get_all_records()
    assert rows[0]["sku"] == "AC2682MS20C20Ldi01" and rows[0]["gross_profit"] == 356_050
    assert rows[0]["customer"] == "Bu Titi" and rows[0]["payment"] == "Cash 1.000.000"
    profit = sheet.book.tabs["Profit"].rows
    assert profit[3][0] == "By month" and profit[4][:7] == ["2026-11", 1, 1, 1_000_000, 643_950, 356_050, 35.6]
    run(bot.text(upd(Msg("laba")), None))
    assert "Laba Wed 25 Nov 2026" in last()[0] and "Gross profit Rp356,050 (35.6%)" in last()[0]
    run(bot.text(upd(Msg(f"revoke {sale.id}")), None))
    press(bot, f"sl:rv:{sale.id}")
    assert "removed (1 row(s))" in last()[0] and sheet.book.tabs["Sales 2026-11"].get_all_records() == []


def test_receipt_photo_in_sales_mode_with_duplicate_guard(tmp_path):
    bot, st, sheet = make_bot(tmp_path, seiko(), master=master())
    st.end_session(st.active_session(1, 2).id)
    bot.vision.read_receipt = lambda images, caption: RECEIPT
    run(bot.text(upd(Msg("2")), None))                                   # menu: 2. Sales
    assert "Sales" in last()[0]
    run(bot.photo(upd(Msg(photo=True)), None))
    text, keys = last()
    assert "Receipt 2026082900001" in text and "AC2682MS20C20Ldi01" in text and "not today" in text
    first = bot.sales_store.latest_pending(1, 2)
    press(bot, f"sl:save:{first.id}")
    assert "saved to Sales 2026-08" in last()[0]
    run(bot.photo(upd(Msg(photo=True)), None))                           # the same receipt again
    assert "is already in the sheet" in last()[0]
    again = bot.sales_store.latest_pending(1, 2)
    press(bot, f"sl:save:{again.id}")
    assert "Save it again anyway?" in last()[0] and len(sheet.book.tabs["Sales 2026-08"].get_all_records()) == 1


def test_pick_correct_and_intake_session_keeps_photos_for_intake(tmp_path):
    bot, st, sheet = make_bot(tmp_path, seiko(), master=master())
    run(bot.text(upd(Msg("jual AC 2682 rose gold 1jt")), None))
    text, keys = last()
    assert "Which one?" in text and "✅ Save" not in keys
    sale = bot.sales_store.latest_pending(1, 2)
    press(bot, f"sl:pick:{sale.id}:1:1")
    assert "AC2682MS20C20Ldi01" in last()[0] and "✅ Save" in last()[1]
    bot.sales_store.update(sale.id, message_id=None)
    run(bot.sales_command(upd(Msg("/jual")), NS(args=[])))                # intake session open: no sales mode
    assert "intake session is still open" in last()[0]
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    assert "Item " in last()[0]                                           # an intake summary, not a sale


def test_receipt_schema_has_no_nullable_fields():
    import json
    assert "anyOf" not in json.dumps(ReceiptRead.model_json_schema())
