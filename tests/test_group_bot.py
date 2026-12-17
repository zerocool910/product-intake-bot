"""Multi-item photo flow through the bot, with fake Telegram / Claude / sheet / master."""

import asyncio
import html
import re
from datetime import date
from types import SimpleNamespace as NS

from intake_bot.bot import IntakeBot
from intake_bot.catalog import Catalog
from intake_bot.item import ItemFields
from intake_bot.master import Product
from intake_bot.store import Store
from intake_bot.vision import PhotoResult
from tests.test_sheet import FakeSheet

USER = NS(id=2, first_name="Ani", full_name="Ani")


class Msg:
    out: list = []
    _n = 0

    def __init__(self, text=None, caption=None, photo=False):
        Msg._n += 1
        self.message_id, self.chat_id, self.text, self.caption = Msg._n, 1, text, caption
        self.from_user, self.reply_to_message, self.media_group_id = USER, None, None
        self.photo = [NS(get_file=self._file)] if photo else None

    async def _file(self):
        async def dl():
            return bytearray(b"\xff\xd8jpeg")
        return NS(download_as_bytearray=dl)

    async def reply_text(self, text, reply_markup=None, **kw):
        rows = getattr(reply_markup, "inline_keyboard", None) if reply_markup else None
        shown = html.unescape(re.sub("<[^>]+>", "", text))   # what Telegram displays
        Msg.out.append((shown, [b.text for r in rows for b in r] if rows else []))
        return Msg()

    async def delete(self):
        pass

    async def _noop(self, *a, **k):
        pass

    def get_bot(self):
        return NS(edit_message_reply_markup=self._noop)


def seen(strap, scol, case, dial):
    return ItemFields(type="watch", brand="Alexandre Christie", strap_type=strap, strap_color=scol,
                      case_color=case, photo_dial_color=dial)


FIVE = [seen("Stainless St.", "Rose Gold", "Rose Gold", "Rose Gold"),
        seen("Stainless St.", "Rose Gold", "Rose Gold", "Brown"),
        seen("Rantai Kombi", "Rose Gold", "Silver", "Brown"),
        seen("Rantai Kombi", "Rose Gold", "Silver", "White"),
        seen("Rantai Kombi", "Rose Gold", "Silver", "Rose Gold")]


def make_bot(tmp_path, items, sure=True, master=None):
    class Vision:
        def propose_items(self, images, caption):
            return PhotoResult(len(items), sure, list(items), "tag cipher: UOOO")
    st = Store(tmp_path / "x.sqlite3")
    sheet = FakeSheet(date(2026, 11, 25))
    bot = IntakeBot(NS(allowed_user_ids={2}, data_dir=tmp_path, timezone="Asia/Jakarta"), Catalog.load(), st,
                    Vision(), sheet, master)
    st.start_session(1, 2, "Ani")
    Msg.out.clear()
    return bot, st, sheet


def run(coro):
    asyncio.run(coro)


def upd(m):
    return NS(effective_message=m, effective_user=USER)


def press(bot, data):
    m = Msg()

    async def ans(*a, **k):
        pass
    run(bot.button(NS(callback_query=NS(data=data, answer=ans, edit_message_reply_markup=m._noop, message=m),
                      effective_user=USER, effective_message=m), None))


def last():
    return Msg.out[-1]


def end_intake(bot, st):
    """Tap End intake (writes the staged items), then open a new session."""
    run(bot.text(upd(Msg("⏹ End intake")), None))
    st.start_session(1, 2, "Ani")


def test_five_watches_one_caption(tmp_path):
    master = NS(by_prefix=lambda p: [x for x in [Product("AC5014SS20C20Ldi11", stock_quantity=2)]
                                     if x.sku.upper().startswith(p.upper())])
    bot, st, sheet = make_bot(tmp_path, FIVE, master=master)
    run(bot.photo(upd(Msg(caption="Ac 5014\nSemua warna 2.000.000\n6 pcs", photo=True)), None))
    text, keys = last()
    assert "Gender: Ladies (from existing AC 5014 products)" in text
    assert "Caption says 6 pcs but the items add up to 5" in text and not any("Confirm" in k for k in keys)
    assert "AC 5014 DT RSG Bd SIL diBRN. L - UOOO" in text and "Tag UOOO matches" in text
    run(bot.text(upd(Msg("2 qty 2")), None))
    text, keys = last()
    assert "✔ 6 pcs = caption 6 pcs" in text and "✅ Confirm all 5" in keys
    press(bot, f"g:{st.latest_pending_group(1, 2).id}:confirm")
    assert "5 item(s), 6 pcs staged" in last()[0] and sheet.current().get_all_records() == []
    confirm_text = last()[0]
    end_intake(bot, st)
    rows = sheet.current().get_all_records()
    assert [(r["preview_sku"], r["quantity"]) for r in rows] == [
        ("AC5014SS20C20Ldi20", 1), ("AC5014SS20C20Ldi11", 2), ("AC5014DT20C18Ldi11", 1),
        ("AC5014DT20C18Ldi01", 1), ("AC5014DT20C18Ldi20", 1)]
    assert "3. AC 5014 DT RSG Bd SIL diBRN. L - UOOO  ·  AC5014DT20C18Ldi11" in confirm_text


def test_no_gender_record_unsure_count_and_remove(tmp_path):
    bot, st, sheet = make_bot(tmp_path, FIVE[:3], sure=False)
    run(bot.photo(upd(Msg(caption="AC 5014 2.000.000", photo=True)), None))
    text, keys = last()
    assert "Gender needed for all" in text and {"G", "L", "G/L"} <= set(keys)
    assert "I count 3 item(s) but I'm not sure" in text
    gid = st.latest_pending_group(1, 2).id
    press(bot, f"g:{gid}:gender:Ladies")
    run(bot.text(upd(Msg("hapus 3")), None))
    text, keys = last()
    assert "— 2 item(s)" in text and "✅ 2 items / 2 pcs is right" in keys
    press(bot, f"g:{gid}:countok")
    assert "✅ Confirm all 2" in last()[1]
    press(bot, f"g:{gid}:confirm")
    end_intake(bot, st)
    assert len(sheet.current().get_all_records()) == 2


def test_single_photo_still_uses_the_single_flow(tmp_path):
    one = [ItemFields(type="watch", brand="Seiko", strap_type="Stainless St.", strap_color="Silver",
                      case_color="Silver")]
    bot, st, sheet = make_bot(tmp_path, one)
    run(bot.photo(upd(Msg(caption="Seiko 1.250.000 sku SRPD53K1 G", photo=True)), None))
    text, keys = last()
    assert text.startswith("Item ") and "✅ Confirm" in keys and st.latest_pending_group(1, 2) is None
    press(bot, f"confirm:{st.latest_pending(1, 2).id}")
    assert "staged" in last()[0] and "🏷 Seiko SRPD53K1 SS SIL Bd SIL. G - DUMO\n🔖 SRPD53K1" in last()[0]


def test_price_and_gender_per_colour_line(tmp_path):
    # Real chat: AC 1044, five watches, one caption with a line per colour.
    def w(strap_color, case, dial):
        return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.",
                          strap_color=strap_color, case_color=case, photo_dial_color=dial)
    photo = [w("Silver", "Silver", "White"), w("Silver", "Silver", "Black"), w("Rose Gold", "Rose Gold", "White"),
             w("Black", "Black", "Black"), w("Rose Gold", "Rose Gold", "Rose Gold")]
    bot, st, sheet = make_bot(tmp_path, photo)
    caption = "AC 1044\nSilver 980.000 L\nFull black 1.180.000 G\nRose Gold 1.180.000 L"
    run(bot.photo(upd(Msg(caption=caption, photo=True)), None))
    gid = st.latest_pending_group(1, 2).id
    got = [(i.fields.supplied_price, i.fields.gender) for i in st.group_items(gid)]
    assert got == [(980_000, "Ladies"), (980_000, "Ladies"), (1_180_000, "Ladies"),
                   (1_180_000, "Gents"), (1_180_000, "Ladies")]
    text, keys = last()
    assert "Prices / gender per item" in text
    assert "Rp980,000 (HBB Rp467,460) · L" in text and "Rp1,180,000 (HBB Rp562,860) · G" in text
    assert "AC 1044 SS BLK Bd BLK. G - DDCO" in text and "✅ Confirm all 5" in keys
    assert "→ AC 1044 SS BLK Bd BLK. G - DDCO\n    🔖 AC1044SS02C02G" in text
    assert "🔖 AC1044SS18C18Ldi01" in text
    press(bot, f"g:{gid}:confirm")
    end_intake(bot, st)
    rows = sheet.current().get_all_records()
    assert [(r["preview_sku"], r["supplied_price"], r["gender"]) for r in rows] == [
        ("AC1044SS18C18Ldi01", 980000, "L"), ("AC1044SS18C18Ldi02", 980000, "L"),
        ("AC1044SS20C20Ldi01", 1180000, "L"), ("AC1044SS02C02G", 1180000, "G"),
        ("AC1044SS20C20Ldi20", 1180000, "L")]


def test_watch_no_caption_line_matches_blocks_until_fixed(tmp_path):
    def w(strap_color, case):
        return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.",
                          strap_color=strap_color, case_color=case)
    bot, st, sheet = make_bot(tmp_path, [w("Silver", "Silver"), w("Gold", "Gold")])
    run(bot.photo(upd(Msg(caption="AC 1044\nSilver 980.000 L", photo=True)), None))
    text, keys = last()
    assert "no caption line matched its colours" in text and not any("Confirm" in k for k in keys)
    run(bot.text(upd(Msg("2 1.180.000 L")), None))    # price + gender: applied directly, no Claude call
    item2 = st.group_items(st.latest_pending_group(1, 2).id)[1].fields
    assert (item2.supplied_price, item2.gender) == (1_180_000, "Ladies") and "[caption:" not in (item2.notes or "")
    text, keys = last()
    assert "no caption line matched" not in text and "✅ Confirm all 2" in keys


def test_colour_list_typo_and_bad_price(tmp_path):
    # Real chat: AC 2C43, "Gold / Rose Golf 1.900.0000 L" (two colours, a typo, a broken price).
    def w(colour, dial):
        return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.",
                          strap_color=colour, case_color=colour, photo_dial_color=dial)
    photo = [w("Gold", "White"), w("Silver", "Navy Blue"), w("Rose Gold", "White")]
    bot, st, sheet = make_bot(tmp_path, photo)
    run(bot.photo(upd(Msg(caption="AC 2C43\nSilver 1.700.000 L\nGold / Rose Golf 1.900.0000 L", photo=True)), None))
    gid = st.latest_pending_group(1, 2).id
    items = st.group_items(gid)
    assert [i.fields.gender for i in items] == ["Ladies"] * 3          # rose gold matched despite the typo
    assert [i.fields.supplied_price for i in items] == [None, 1_700_000, None]   # broken price never guessed
    text, keys = last()
    assert "'Rose Golf' read as Rose Gold" in text
    assert text.count("price '1.900.0000'") == 2 and "Gender needed" not in text and "Gender missing" not in text
    assert "no caption line matched" not in text and not any("Confirm" in k for k in keys)
    run(bot.text(upd(Msg("1,3 1.900.000")), None))                   # both broken-price watches at once
    items = st.group_items(gid)
    assert [i.fields.supplied_price for i in items] == [1_900_000, 1_700_000, 1_900_000]
    assert "✅ Confirm all 3" in last()[1]


def test_gender_buttons_fill_only_missing(tmp_path):
    def w(colour):
        return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.",
                          strap_color=colour, case_color=colour)
    bot, st, sheet = make_bot(tmp_path, [w("Silver"), w("Black")])
    run(bot.photo(upd(Msg(caption="AC 1044 980.000\nSilver G", photo=True)), None))
    text, keys = last()
    assert "Gender missing for item 2" in text
    press(bot, f"g:{st.latest_pending_group(1, 2).id}:gender:Ladies")
    assert [i.fields.gender for i in st.group_items(st.latest_pending_group(1, 2).id)] == ["Gents", "Ladies"]


# --- AC 1007LD: one caption line per watch, top to bottom; size as a sanity check ---

AC1007 = "AC 1007LD dial black L 950.000\nAC 1007LD dial black G 950.000\n" \
         "AC 1007LD dial silver L 950.000\nAC 1007LD dial silver G 950.000"


def watch(dial, mm=None):
    return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.", strap_color="Silver",
                      case_color="Silver", photo_dial_color=dial, photo_size_mm=mm)


def test_dial_lines_follow_the_caption_top_to_bottom(tmp_path):
    items = [watch("Black", 30), watch("Black", 42), watch("Silver", 30), watch("Silver", 42)]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=AC1007, photo=True)), None))
    shown = last()[0]
    assert "same code as item" not in shown
    assert "gender needed" not in shown.lower()
    assert shown.count("    Rp950,000") == 4 and "≈42 mm" in shown
    assert [l[-1] for l in shown.splitlines() if l.startswith("    Rp950,000")] == ["L", "G", "L", "G"]
    assert "Gents but looks smaller" not in shown


def test_size_warns_when_the_caption_order_disagrees(tmp_path):
    items = [watch("Black", 42), watch("Black", 30), watch("Silver", 30), watch("Silver", 42)]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=AC1007, photo=True)), None))
    shown = last()[0]
    assert "Ladies but looks bigger" in shown and "tukar 1 2" in shown


def test_gender_proposed_from_size_when_not_given(tmp_path):
    items = [watch("Black", 41), watch("Black", 28)]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="AC 1007LD 950.000", photo=True)), None))
    shown = last()[0]
    assert "guessed from the size" in shown and "Confirm all" not in " ".join(last()[1])


def test_tukar_swaps_gender_and_price_between_two_watches(tmp_path):
    items = [watch("Black", 42), watch("Black", 30), watch("Silver", 30), watch("Silver", 42)]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=AC1007, photo=True)), None))
    run(bot.text(upd(Msg("tukar 1 2")), None))
    shown = last()[0]
    assert "looks bigger" not in shown and "looks smaller" not in shown
    assert "AC1007LDSS18C18Gdi02" in shown and "AC1007LDSS18C18Ldi02" in shown


def test_gender_from_size_relative_and_absolute():
    from intake_bot.group import gender_from_size, parse_command
    a, b = ItemFields(photo_size_mm=42), ItemFields(photo_size_mm=30)
    assert gender_from_size([a, b]) == {0: "Gents", 1: "Ladies"}
    assert gender_from_size([ItemFields(photo_size_mm=36)]) == {}          # in between: no guess
    assert gender_from_size([ItemFields(photo_size_mm=44)]) == {0: "Gents"}
    assert gender_from_size([ItemFields(photo_size_mm=42, gender="Ladies"), b]) == {1: "Ladies"}
    assert parse_command("tukar 1 2") == ("swap", [1, 2], "")


def test_label_codes_are_placed_without_rec_and_checked_against_gender(tmp_path, monkeypatch):
    from intake_bot import bot as botmod
    from intake_bot.barcode import Scanned
    labels = [("ACF1007MDBSSBA", 0.5, 0.1), ("ACF1007LDBSSBA", 0.5, 0.35),
              ("ACF1007MDBSSSL", 0.5, 0.6), ("ACF1007LDBSSSL", 0.5, 0.85)]
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: Scanned([c for c, *_ in labels], labels))
    # Claude's centres put the watches in an order that doesn't match the labels' y order.
    items = [watch("Black", 40), watch("Black", 30), watch("Silver", 40), watch("Silver", 30)]
    for f, y in zip(items, (0.85, 0.1, 0.35, 0.6)):
        f.photo_x, f.photo_y = 0.5, y
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=AC1007.replace("1007LD dial black L", "1007MD dial black G")
                          .replace("1007LD dial black G", "1007LD dial black L")
                          .replace("1007LD dial silver L", "1007MD dial silver G")
                          .replace("1007LD dial silver G", "1007LD dial silver L"), photo=True)), None))
    shown = last()[0]
    assert "not placed" not in shown
    lines = shown.splitlines()
    for code, gender in (("ACF1007MDBSSBA", "G"), ("ACF1007LDBSSBA", "L"), ("ACF1007MDBSSSL", "G"), ("ACF1007LDBSSSL", "L")):
        row = next(n for n, l in enumerate(lines) if code in l)
        assert lines[row + 1].strip().endswith(gender)


def test_gender_comes_from_the_label_when_the_caption_has_none(tmp_path, monkeypatch):
    from intake_bot import bot as botmod
    from intake_bot.barcode import Scanned
    labels = [("ACF1007MDBSSBA", 0.5, 0.2), ("ACF1007LDBSSBA", 0.5, 0.7)]
    monkeypatch.setattr(botmod, "scan_barcodes", lambda images, rec=False: Scanned([c for c, *_ in labels], labels))
    items = [watch("Black", 40), watch("Black", 30)]
    for f, y in zip(items, (0.2, 0.7)):
        f.photo_x, f.photo_y = 0.5, y
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="AC 1007 dial black 950.000", photo=True)), None))
    shown = last()[0]
    assert "Gender needed" not in shown and "guessed from the size" not in shown
    assert "label code" in shown and "Gender: Gents, Ladies" in shown


def test_full_caption_lines_without_dial_word_are_one_per_watch(tmp_path):
    cap = ("AC 1007MD rose gold 1.100.000 G\nAC 1007MD black 1.100.000 G\nAC 1007LD black 1.100.000 L\n"
           "AC 1007LD rose gold dial rg 1.100.000 L\nAC 1007LD rose gold dial wht 1.100.000 L")
    items = [watch("Black", 40), watch("Black", 40), watch("Black", 34), watch("Rose Gold", 34), watch("White", 34)]
    for f, c in zip(items, ("Rose Gold", "Black", "Black", "Rose Gold", "Rose Gold")):
        f.case_color = f.strap_color = c
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    shown = last()[0]
    assert "same code as item" not in shown
    assert [l[-1] for l in shown.splitlines() if l.startswith("    Rp1,100,000")] == ["G", "G", "L", "L", "L"]


def test_model_named_once_groups_but_repeated_means_one_watch_per_line(tmp_path):
    items = [watch("Black", 40), watch("Black", 30)]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="AC 1007MD 1.100.000 G\nAC 1007LD 1.050.000 L", photo=True)), None))
    shown = last()[0]
    assert "Rp1,050,000" in shown and "Rp1,100,000" in shown
    run(bot.text(upd(Msg("hapus 2")), None)) if False else None
    bot2, st2, _ = make_bot(tmp_path / "b", items) if (tmp_path / "b").mkdir() is None else None
    run(bot2.photo(upd(Msg(caption="AC 1007\n1.100.000 G\n1.050.000 L", photo=True)), None))
    grouped = last()[0]
    assert not ("Rp1,050,000" in grouped and "Rp1,100,000" in grouped)    # named once: one shared caption


def test_one_plain_line_plus_dial_lines_with_the_model_are_all_per_watch(tmp_path):
    cap = ("AC 1007MD rose gold 1.100.000 G\nAC 1007MD dial black 1.100.000 G\nAC 1007LD dial black 1.100.000 L\n"
           "AC 1007LD rose gold dial rg 1.100.000 L\nAC 1007LD rose gold dial wht 1.100.000 L")
    items = [watch("Black", 40), watch("Black", 40), watch("Black", 34), watch("Rose Gold", 34), watch("White", 34)]
    for f, c in zip(items, ("Rose Gold", "Black", "Black", "Rose Gold", "Rose Gold")):
        f.case_color = f.strap_color = c
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    shown = last()[0]
    assert "caption line(s)" not in shown and "no price" not in shown
    assert [l[-1] for l in shown.splitlines() if l.startswith("    Rp1,100,000")] == ["G", "G", "L", "L", "L"]


def test_line_count_not_matching_watch_count_is_said_once(tmp_path):
    items = [watch("Black", 40), watch("Black", 40), watch("Black", 34), watch("Rose Gold", 34), watch("Silver", 36)]
    for f in items:
        f.manufacturer_sku = "ACF1007MDBBRBA"
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=AC1007.replace("LD dial black L", "MD dial black G", 1), photo=True)), None))
    text, keys = last()
    assert text.count("the caption has 4 line(s)") == 1 and "photo shows 5 watches" in text
    assert "supplied_price is missing" not in text and "caption line(s) for" not in text
    assert not any("Confirm" in k for k in keys)
    assert "ACF1007MDBBRBA —" not in text.split("\n")[0]


def _w(strap, case, dial):
    return ItemFields(type="watch", brand="Alexandre Christie", strap_type="Stainless St.", strap_color=strap,
                      case_color=case, photo_dial_color=dial)


def test_colour_lines_price_each_watch_and_the_summary_shows_the_caption_check(tmp_path):
    cap = "AC 6239MC\nSilver 2.700.000 G\nBlack 2.800.000 G\nBlack Rose Gold 2.800.000 G"
    items = [_w("Silver", "Black", "White"), _w("Silver", "Black", "Black"), _w("Black", "Black", "Black"),
             _w("Black", "Rose Gold", "Black")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    shown = last()[0]
    prices = [l.strip().split(" ")[0] for l in shown.splitlines() if l.startswith("    Rp")]
    assert prices == ["Rp2,700,000", "Rp2,700,000", "Rp2,800,000", "Rp2,800,000"]
    assert "Caption check" in shown and "Silver 2.700.000 G → 1,2" in shown and "Black Rose Gold 2.800.000 G → 4" in shown


def test_a_caption_line_no_watch_matched_is_flagged_and_blocks_confirm(tmp_path):
    cap = "AC 6239MC\nSilver 2.700.000 G\nGold 2.900.000 G"
    items = [_w("Silver", "Silver", "White"), _w("Silver", "Silver", "Black")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    text, keys = last()
    assert "Caption line not used" in text and "Gold 2.900.000 G" in text
    assert not any("Confirm" in k for k in keys)


def test_unreadable_colour_line_does_not_leak_its_price_to_every_watch(tmp_path):
    cap = "AC 6239MC\nSilver 2.700.000 G\nBlak Rosegoldd 2.800.000 G"
    items = [_w("Silver", "Silver", "White"), _w("Black", "Rose Gold", "Black")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    text, keys = last()
    assert text.count("Rp2,800,000") == 0 and "Caption line not used" in text


# --- the fixed caption pattern for AC / EXP / CA (structured.py) ---

PATTERN = ("AC 6141MD\n1 pcs SS Silver Bd Silver dial White G 1.900.000\n"
           "1 pcs SS Black Bd Rose Gold G 2.100.000")


def test_pattern_parser_reads_every_field():
    from intake_bot.structured import parse_structured
    st = parse_structured(Catalog.load(), PATTERN)
    assert not st.problems and st.total == 2 and st.ref_code == "6141MD"
    a, b = (l.fields for l in st.lines)
    assert (a.strap_type, a.strap_color, a.case_color, a.dial_color, a.gender, a.supplied_price) == \
        ("Stainless St.", "Silver", "Silver", "White", "Gents", 1900000)
    assert (b.strap_color, b.case_color, b.dial_color, b.supplied_price, b.quantity) == ("Black", "Rose Gold", None, 2100000, 1)


def test_pattern_parser_reports_bad_lines_not_guesses():
    from intake_bot.structured import parse_structured
    st = parse_structured(Catalog.load(), "AC 6141MD\n1 pcs SS Silvr Bd Silver G 1.900.000\n"
                                          "2 pcs SS Black Rose Gold G 2.100.000\n1 pcs SS Black Bd Black dial White 2.100.000")
    assert len(st.problems) == 3
    assert any("strap colour" in p for p in st.problems) and any("Bd" in p for p in st.problems)
    assert any("gender" in p for p in st.problems)


def test_not_the_pattern_falls_back_to_the_normal_parser():
    from intake_bot.structured import parse_structured
    assert parse_structured(Catalog.load(), "AC 5014\nSemua warna 2.000.000\n6 pcs") is None
    assert parse_structured(Catalog.load(), "Seiko SRPD53K1 1.250.000 G") is None


def test_pattern_caption_builds_one_item_per_line_and_validates_against_the_photo(tmp_path):
    items = [_w("Black", "Rose Gold", "Black"), _w("Silver", "Silver", "White")]    # photo order differs
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=PATTERN, photo=True)), None))
    text, keys = last()
    assert "AC6141MDSS18C18Gdi01" in text and "Rp1,900,000" in text and "Rp2,100,000" in text
    assert "captioncheck" not in text and "check the photo against the caption" not in text
    assert any("Confirm" in k for k in keys)


def test_pattern_caption_warns_when_the_photo_disagrees(tmp_path):
    items = [_w("Silver", "Silver", "Black"), _w("Black", "Black", "Black")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=PATTERN, photo=True)), None))
    text, keys = last()
    assert "check the photo against the caption" in text and "dial Black (caption White)" in text


def test_pattern_caption_count_must_match_the_photo(tmp_path):
    items = [_w("Silver", "Silver", "White")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=PATTERN, photo=True)), None))
    text, keys = last()
    assert "the caption lists 2 pcs but I see 1 watch" in text and not any("Confirm" in k for k in keys)


def test_bad_pattern_caption_is_rejected_before_reading_the_photo(tmp_path):
    items = [_w("Silver", "Silver", "White")]
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption="AC 6141MD\n1 pcs SS Silver Silver G 1.900.000", photo=True)), None))
    assert "Caption not accepted" in last()[0] and "Bd" in last()[0]


def test_kombi_is_the_two_tone_strap_and_shorthand_colours_are_read():
    from intake_bot.structured import parse_structured
    st = parse_structured(Catalog.load(), "AC 8690\n1pcs SS Sil Bd Sil dial Black 1.050.000 G\n"
                                          "1pcs SS Kombi RG Bd Sil dial White 1.300.000 L\n"
                                          "1pcs Kombi Rose Gold Bd Silver dial White 1.300.000 L")
    assert not st.problems
    a, b, c = (l.fields for l in st.lines)
    assert (a.strap_type, a.strap_color, a.case_color, a.dial_color) == ("Stainless St.", "Silver", "Silver", "Black")
    assert (b.strap_type, b.strap_color, b.case_color, b.dial_color, b.gender, b.supplied_price) == \
        ("Rantai Kombi", "Rose Gold", "Silver", "White", "Ladies", 1300000)
    assert (c.strap_type, c.strap_color) == ("Rantai Kombi", "Rose Gold")


def test_one_typo_gives_one_message_not_a_cascade():
    from intake_bot.structured import parse_structured
    st = parse_structured(Catalog.load(), "AC 8690\n1pcs SS Slvr Bd Sil dial White 1.300.000 L")
    assert len(st.problems) == 1 and "strap colour not recognised ('Slvr')" in st.problems[0]


def test_the_ac8690_caption_goes_through_with_the_kombi_line(tmp_path):
    cap = ("AC 8690\n1pcs SS Sil Bd Sil dial Black 1.050.000 G\n1pcs SS Sil Bd Sil dial White 1.050.000 G\n"
           "1pcs SS Sil Bd Sil dial White 1.050.000 L\n1pcs SS Kombi RG Bd Sil dial White 1.300.000 L")
    items = [_w("Silver", "Silver", "Black"), _w("Silver", "Silver", "White"), _w("Silver", "Silver", "White"),
             _w("Rose Gold", "Silver", "White")]
    items[3].strap_type = "Rantai Kombi"
    bot, st, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    text, keys = last()
    assert "Caption not accepted" not in text and "4 item(s)" in text
    assert "Rp1,300,000" in text and "DT" in text and any("Confirm" in k for k in keys)


# --- Bezel (Bz): a Unique Descriptor of the highest order ---

def test_bezel_comes_first_in_the_descriptor_and_the_sku():
    from intake_bot.item import review
    cat = Catalog.load()
    f = ItemFields(type="watch", brand="Alexandre Christie", ref_code="6141B2B", strap_type="Stainless St.",
                   strap_color="Silver", case_color="Silver", gender="Ladies", supplied_price=2_300_000,
                   bezel_color="Black", dial_color="White")
    r = review(cat, f)
    assert " bzBLK-diWHT. L" in r.name and "bz02di" in r.sku and r.sku.index("bz02") < r.sku.index("di")
    plain = review(cat, f.model_copy(update={"bezel_color": None, "dial_color": None}))
    assert plain.sku and r.sku.startswith(plain.sku)


def test_bz_in_the_pattern_caption_makes_watches_distinct(tmp_path):
    from intake_bot.structured import parse_structured
    cap = ("AC 6141B2B\n1pcs SS Sil Bd Sil Bz Blk dial white 2.300.000 L\n"
           "1pcs SS Sil Bd Sil Bz Blue dial white 2.300.000 L\n1pcs SS Sil Bd Sil Bz Blk dial Black 2.300.000 L")
    st = parse_structured(Catalog.load(), cap)
    assert not st.problems and [l.fields.bezel_color for l in st.lines] == ["Black", "Blue", "Black"]
    items = [_w("Silver", "Silver", "White"), _w("Silver", "Silver", "White"), _w("Silver", "Silver", "Black")]
    bot, store, _ = make_bot(tmp_path, items)
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    text, keys = last()
    assert "bzBLK-diWHT" in text and "bzBLU-diWHT" in text
    assert "same code as item" not in text and "accounting can't tell" not in text
    assert any("Confirm" in k for k in keys)


def test_sc_is_stainless_steel_ceramic_and_the_old_wording_gets_a_pointer():
    from intake_bot.structured import parse_structured
    cat = Catalog.load()
    ok = parse_structured(cat, "AC 2294\n1pcs SC Pink Bd RG dial pink 2.500.000 L\n1pcs SC Black Bd RG dial black 2.500.000 L")
    assert not ok.problems
    f = ok.lines[0].fields
    assert (f.strap_type, f.strap_color, f.case_color, f.dial_color) == ("Stainless St. Ceramic", "Pink", "Rose Gold", "Pink")
    bad = parse_structured(cat, "AC 2294\n1pcs SS RG ceramic pink bd rg dial pink 2.500.000 L")
    assert len(bad.problems) == 1 and "SC" in bad.problems[0] and "1pcs SC Pink Bd" in bad.problems[0]


def test_a_failing_duplicate_check_is_shown_not_swallowed(tmp_path):
    items = [_w("Silver", "Silver", "White"), _w("Black", "Black", "Black")]
    bot, st, sheet = make_bot(tmp_path, items)

    def boom(row):
        raise RuntimeError("sheet unreachable")
    sheet.similar = boom
    run(bot.photo(upd(Msg(caption=PATTERN, photo=True)), None))
    assert "Couldn't check the sheet for duplicate names" in last()[0]


def test_every_strap_type_in_the_catalogue_is_accepted_by_code_and_name():
    from intake_bot.structured import parse_structured
    cat = Catalog.load()
    for strap in cat.strap_types.items:
        for token in (strap.code, strap.name):
            s = parse_structured(cat, f"AC 1007\n1 pcs {token} Black Bd Silver L 1.000.000")
            assert s is not None and not s.problems, (token, s and s.problems)
            assert strap.name in repr(s.lines[0]), (token, s.lines[0])


def test_shorthand_aliases_all_point_at_real_catalogue_names():
    from intake_bot import structured
    cat = Catalog.load()
    for alias, name in structured._SHORTHAND["strap_types"].items():
        assert cat.strap_types.get(name), (alias, name)
    for alias, name in structured._SHORTHAND["colors"].items():
        assert cat.colors.get(name), (alias, name)


def test_strap_shorthand_spellings():
    from intake_bot.structured import parse_structured
    cat = Catalog.load()
    for token, name in [("RB", "Rubber"), ("karet", "Rubber"), ("SC", "Stainless St. Ceramic"),
                        ("SS ceramic", "Stainless St. Ceramic"), ("SM", "Stainless St. Mica"),
                        ("SS", "Stainless St."), ("Kombi", "Rantai Kombi"), ("SS Kombi", "Rantai Kombi"),
                        ("canvas", "Kanvas"), ("CF", "Carbon Fibre")]:
        s = parse_structured(cat, f"AC 1007\n1 pcs {token} Black Bd Silver L 1.000.000")
        assert s and not s.problems, (token, s and s.problems)
        assert name in repr(s.lines[0]), (token, s.lines[0])


def test_unknown_colour_gets_a_did_you_mean_but_is_not_applied():
    from intake_bot.structured import parse_structured
    s = parse_structured(Catalog.load(), "AC 2744BFR\n1 pcs RB Black Bd Black bz RH 1.450.000 L")
    msg = " ".join(s.problems)
    assert "'RH'" in msg and "did you mean RG (Rose Gold)" in msg


def _cmd(bot, fn, *args):
    Msg.out.clear()
    run(getattr(bot, fn)(upd(Msg()), NS(args=list(args))))
    return Msg.out[-1][0]


def test_add_list_remove_colour_and_strap(tmp_path):
    from intake_bot import extras
    from intake_bot.structured import parse_structured
    bot, _, _ = make_bot(tmp_path, [])
    assert "WHT" in _cmd(bot, "colors_command") and "White" in Msg.out[-1][0]

    out = _cmd(bot, "addcolor_command", "RHD", "Rhodium")
    assert "Added RHD — Rhodium" in out and "colour number 24" in out and "accounting" in out
    listed = _cmd(bot, "colors_command")
    assert "RHD" in listed and "Rhodium" in listed and "➕" in listed

    out = _cmd(bot, "addstrap_command", "TM", "Titanium", "Mesh")
    assert "Added TM — Titanium Mesh" in out
    assert "TM" in _cmd(bot, "straps_command")

    # usable in the caption pattern right away (and by the vision prompt's list)
    s = parse_structured(bot.catalog, "AC 1007\n1 pcs TM Rhodium Bd Rhodium L 1.000.000")
    assert s and not s.problems, s and s.problems
    assert "Rhodium" in bot.catalog.colors.names()

    # survives a restart
    from intake_bot.catalog import Catalog
    fresh = Catalog.load()
    extras.apply(fresh, tmp_path / extras.FILE_NAME)
    assert fresh.colors.get("RHD") and fresh.strap_types.get("TM")

    assert "Removed RHD" in _cmd(bot, "delcolor_command", "RHD")
    assert not bot.catalog.colors.get("RHD")


def test_add_rejects_duplicates_bad_codes_and_removing_accounting_rows(tmp_path):
    bot, _, _ = make_bot(tmp_path, [])
    assert "Already there: BLK — Black" in _cmd(bot, "addcolor_command", "XYZ", "black")
    assert "Already there" in _cmd(bot, "addcolor_command", "BLK", "Jet")
    assert "3 letters" in _cmd(bot, "addcolor_command", "RH", "Rhodium")
    assert "2 letters" in _cmd(bot, "addstrap_command", "TIT", "Titan")
    assert "comes from the accounting tables" in _cmd(bot, "delcolor_command", "BLK")
    assert "Add a colour" in _cmd(bot, "addcolor_command", "RHD")
    assert not (tmp_path / "extra_codes.yaml").exists()


def test_a_row_later_added_to_config_wins_over_the_bot_copy(tmp_path):
    from intake_bot import extras
    bot, _, _ = make_bot(tmp_path, [])
    _cmd(bot, "addcolor_command", "BNZ", "Bronze")
    cat = Catalog.load()
    cat.colors = type(cat.colors)(cat.colors.items + [type(cat.colors.items[0])(name="Bronze", code="BRZ", number="24")])
    extras.apply(cat, tmp_path / extras.FILE_NAME)
    assert [c.code for c in cat.colors.items if c.name == "Bronze"] == ["BRZ"]
    assert cat.colors.get("BNZ") is None


def _line(cat, text):
    from intake_bot.structured import parse_structured
    s = parse_structured(cat, "AC 2744BFR\n" + text)
    return s


def test_every_unique_descriptor_is_read_and_named_in_order():
    from intake_bot.item import review
    cat = Catalog.load()
    cases = {
        "bezel": ("1 pcs RB Black Bd Black Bz Blk 1.450.000 L", "bzBLK", "bz02"),
        "dial": ("1 pcs RB Black Bd Black dial White 1.450.000 L", "diWHT", "di01"),
        "dial+index": ("1 pcs RB Black Bd Black dial White index Baton 1.450.000 L", "diWHT-idxBTN", "di01idxBTN"),
        "crown": ("1 pcs RB Black Bd Black dial White index Baton crown Rose Gold 1.450.000 L",
                  "diWHT-idxBTN-crRSG", "di01idxBTNcr20"),
        "crown shorthand": ("1 pcs RB Black Bd Black dial White index Baton crown RG 1.450.000 L",
                            "diWHT-idxBTN-crRSG", "di01idxBTNcr20"),
        "all four": ("1 pcs RB Black Bd Black Bz Blk dial White index Baton crown RG 1.450.000 L",
                     "bzBLK-diWHT-idxBTN-crRSG", "bz02di01idxBTNcr20"),
    }
    for label, (text, in_name, in_sku) in cases.items():
        s = _line(cat, text)
        assert s and not s.problems, (label, s and s.problems)
        r = review(cat, s.lines[0].fields)
        assert r.ok, (label, r.problems if hasattr(r, "problems") else r)
        assert in_name in r.name, (label, r.name)
        assert in_sku in r.sku, (label, r.sku)


def test_crown_stands_alone_like_accounting_056dabc():
    from intake_bot.item import review
    cat = Catalog.load()
    cases = {
        "crown only": ("1 pcs RB Black Bd Black crown RG 1.450.000 L", "BLK. L", "crRSG", "cr20"),
        "bezel + crown": ("1 pcs RB Black Bd Black Bz Blk crown RG 1.450.000 L", "bzBLK-crRSG", "bz02cr20"),
        "bezel + dial + crown": ("1 pcs RB Black Bd Black Bz Blk dial Black crown RG 1.450.000 L",
                                 "bzBLK-diBLK-crRSG", "bz02di02cr20"),
    }
    for label, (text, *want) in cases.items():
        s = _line(cat, text)
        assert s and not s.problems, (label, s and s.problems)
        r = review(cat, s.lines[0].fields)
        assert r.ok, (label, r.errors)
        assert want[-2] in r.name and r.sku.endswith(want[-1]), (label, r.name, r.sku)
    # the index segment still needs a dial
    s = _line(cat, "1 pcs RB Black Bd Black index Baton 1.450.000 L")
    assert any("index needs a dial colour first" in p for p in s.problems)


def test_a_bad_price_is_hinted_and_index_needs_a_dial():
    cat = Catalog.load()
    s = _line(cat, "1pcs RB Black Bd Black Bz Blk index RG 1.4500.000 L")
    msg = " ".join(s.problems)
    assert "looks like 1.450.000" in msg
    assert "index needs a dial colour first" in msg      # accounting: index segment follows a dial


def test_index_segment_can_be_a_type_a_colour_or_both_like_accounting_b7e4b25():
    from intake_bot.item import review, to_import_row
    cat = Catalog.load()
    base = "1 pcs RB Black Bd Black dial White "
    cases = [
        ("index Baton", "diWHT-idxBTN", "di01idxBTN"),                 # unchanged
        ("index RG", "diWHT-idxRSG", "di01idx20"),
        ("index Baton RG", "diWHT-idxBTN-RSG", "di01idxBTN20"),
        ("index Baton Rose Gold crown Silver", "diWHT-idxBTN-RSG-crSIL", "di01idxBTN20cr18"),
        ("index RG crown Silver", "diWHT-idxRSG-crSIL", "di01idx20cr18"),
        ("Baton", "diWHT-idxBTN", "di01idxBTN"),                       # bare type still works
    ]
    for tail, in_name, in_sku in cases:
        s = _line(cat, base + tail + " 1.450.000 L")
        assert s and not s.problems, (tail, s and s.problems)
        f = s.lines[0].fields
        r = review(cat, f)
        assert r.ok and in_name in r.name and r.sku.endswith(in_sku), (tail, r.name, r.sku)
    f = _line(cat, base + "index Baton RG 1.450.000 L").lines[0].fields
    assert f.index_type == "Baton" and f.index_color == "Rose Gold"


def test_index_colour_alone_needs_a_dial():
    cat = Catalog.load()
    s = _line(cat, "1 pcs RB Black Bd Black index RG 1.450.000 L")
    assert any("index needs a dial colour first" in p for p in s.problems)
    s = _line(cat, "1 pcs RB Black Bd Black dial White index Xyz 1.450.000 L")
    assert any("index 'Xyz' not recognised" in p for p in s.problems)


def test_index_colour_is_written_as_an_import_column(tmp_path):
    from intake_bot.item import LEGEND
    from intake_bot.sheet import HEADER
    assert HEADER[-1] == "index_color" and LEGEND["index_color"][3] is True
    cap = ("AC 2744BFR\n1pcs RB Black Bd Black Bz Blk dial White index Baton RG 1.450.000 L\n"
           "1pcs RB Black Bd Black Bz Blk dial White index Baton Silver 1.450.000 L")
    bot, st, sheet = make_bot(tmp_path, [_w("Black", "Black", "White"), _w("Black", "Black", "White")])
    run(bot.photo(upd(Msg(caption=cap, photo=True)), None))
    text, keys = last()
    assert "bzBLK-diWHT-idxBTN-RSG" in text and "bzBLK-diWHT-idxBTN-SIL" in text, text
    assert "same code as item" not in text
    assert any("Confirm" in k for k in keys)
    from intake_bot.item import review
    st_ = __import__("intake_bot.structured", fromlist=["x"]).parse_structured(Catalog.load(), cap)
    f = st_.lines[0].fields
    row = bot._build_row(NS(id="x", user_name="Ani", user_id=2, photos=[], fields=f), review(bot.catalog, f), "2026-12-17")
    assert row["index_color"] == "Rose Gold" and row["index_type"] == "Baton" and row["bezel_color"] == "Black"
    assert set(row) >= set(HEADER)


def test_descriptor_keyword_short_forms_idx_di_cr():
    from intake_bot.item import review
    cat = Catalog.load()
    s = _line(cat, "1pcs RB Blk Bd blk dial blk idx grey crown black 1.350.000 G")
    assert s and not s.problems, s and s.problems
    f = s.lines[0].fields
    assert (f.dial_color, f.index_color, f.crown_color) == ("Black", "Grey", "Black")
    short = _line(cat, "1pcs RB Blk Bd blk di blk idx Baton grey cr rg 1.350.000 G").lines[0].fields
    assert (short.dial_color, short.index_type, short.index_color, short.crown_color) == ("Black", "Baton", "Grey", "Rose Gold")
    assert "diBLK-idxBTN-GRY-crRSG" in review(cat, short).name


def test_free_text_caption_reads_bezel_dial_index_crown():
    from intake_bot.caption import parse_caption
    from intake_bot.item import review
    cat = Catalog.load()
    f = parse_caption(cat, "AC 9361LH RB blk bd blk bz blk dial white idx baton rg crown silver 1.200.000 L")
    assert (f.bezel_color, f.dial_color, f.index_type, f.index_color, f.crown_color) == \
        ("Black", "White", "Baton", "Rose Gold", "Silver")
    assert (f.strap_type, f.case_color, f.supplied_price, f.gender) == ("Rubber", "Black", 1_200_000, "Ladies")
    assert "bzBLK-diWHT-idxBTN-RSG-crSIL" in review(cat, f).name
    # ordinary words are never read as descriptors
    g = parse_caption(cat, "AC 9361LH RB blk bd blk 1.200.000 L crown")
    assert g.crown_color is None and g.supplied_price == 1_200_000


def test_the_ac9361lh_caption_gets_bezel_and_crown_in_name_and_sku():
    from intake_bot.caption import parse_caption
    from intake_bot.item import review
    cat = Catalog.load()
    f = parse_caption(cat, "AC 9361LH RB blk bd blk bz blk crown rg 1.200.000 L")
    assert f.bezel_color == "Black" and f.crown_color == "Rose Gold"
    r = review(cat, f)
    assert r.ok and r.sku == "AC9361LHRB02C02Lbz02cr20" and " bzBLK-crRSG. L" in r.name
    plain = review(cat, parse_caption(cat, "AC 9361LH RB blk bd blk 1.200.000 L"))
    assert plain.sku == "AC9361LHRB02C02L"      # the other watch keeps its SKU