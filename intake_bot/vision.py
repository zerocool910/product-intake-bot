"""Claude calls: propose fields from photos, and apply plain-language corrections.

Claude only picks values from the closed code lists. Names, SKUs, the
cipher and prices are computed by ordinary code (naming.py / pricing.py).
"""

from __future__ import annotations

import base64
import json
import logging
import re

from typing import Literal, Optional

import anthropic
from dataclasses import dataclass

from pydantic import BaseModel

from .catalog import Catalog
from .item import ItemFields

log = logging.getLogger(__name__)

# Fields Claude must never fill from a photo: business inputs, not visual facts.
NOT_FROM_PHOTO = ("gender", "supplied_price", "selling_price", "cost_price", "quantity", "ref_code", "category")


class VisionError(RuntimeError):
    pass


def _rules(catalog: Catalog) -> str:
    return "\n".join([
        "Allowed values (use the name exactly as written, or null):",
        f"- brand: {', '.join(catalog.brands.names())}",
        f"- strap_type: {', '.join(catalog.strap_types.names())}",
        f"- colors (strap_color, case_color, dial_color, crown_color): {', '.join(catalog.colors.names())}",
        f"- index_type: {', '.join(catalog.index_types.names())}",
        "- type: watch or clock",
    ])


def _system(catalog: Catalog) -> str:
    # Stable across requests so it can be prompt-cached.
    return f"""You help staff at a watch shop log incoming stock. You look at photos of one or more items \
(the items themselves, and sometimes price tags or boxes) and fill in its catalog attributes.

{_rules(catalog)}

How to fill the fields:
- Strap vs case: strap_color is the band/bracelet; case_color is the watch body (bezel/case). \
"Stainless St." is a metal bracelet; "Leather", "Rubber", "Kanvas" etc. are straps.
- manufacturer_sku: only if a model/reference code (e.g. SRPD53K1) is clearly printed on a tag, \
caseback, or box in the photo. Copy it exactly.
- barcode_digits: if a barcode (EAN/UPC) on a tag or box belongs to that item, copy the digits printed \
under the bars exactly, all of them. "" if there is none, it isn't clearly that item's, or any digit is unreadable.
- Price tags in this shop show a letter cipher (e.g. "EBB"). If you see one, copy the letters \
into notes as "tag cipher: EBB". Do not try to decode it.
- dial_color and index_type: the dial's color and the hour-marker style (Numeral, Baton, Roman), \
if you can see them. Null if not visible or not in the list.
- diameter_mm: your rough estimate of each watch's CASE diameter in mm (without the crown). Judge it \
by comparing the watches with each other in the photo, and against things of known size: the strap or \
bracelet width at the lugs (men's usually 18-22 mm, ladies' 10-16 mm), a printed label or QR code, a \
hand. Men's watches are roughly 38-46 mm, ladies' roughly 24-36 mm; in one photo the bigger ones are \
the men's. A rough number is fine; 0 if you can't tell. Never put gender in the output.
- Never fill gender, prices, quantity, ref_code or category. Those come from staff, not the photo.
- A photo may show SEVERAL items. Count them and give one entry per item, position 1, 2, 3 … in reading
order: items in a row go left to right; items stacked in a column go TOP to BOTTOM; a grid goes row by row
from the top, each row left to right. Also give each item's centre as x and y (fractions of the photo's
width and height, e.g. x 0.4, y 0.15 = 40 % from the left, 15 % from the top); 0 if you can't tell. Set count_sure to false if items overlap, are cut off or hidden,
or you are not sure of the count. Identical-looking items are still separate entries.
- A bracelet mixing silver links with rose-gold or gold links is "Rantai Kombi"; its strap_color is the
accent color (Rose Gold / Gold) and case_color is the case metal (often Silver).
- Handwritten tags often show the model number and a letter price cipher (e.g. "5014" and "UOOO"): put the
cipher in notes as "tag cipher: UOOO". Other handwritten numbers on tags mean nothing; ignore them.
- Put every field you filled but are not sure about into `uncertain`. A wrong value that looks right \
ends up printed on a tag, so leaving a field null or marking it uncertain is always better than guessing.
- Keep notes short (one or two lines)."""


def _effort_config(effort: str) -> dict:
    return {"effort": effort}


# What Claude fills in. Kept separate from ItemFields because the API caps a
# structured-output schema at 16 nullable/union fields, and ItemFields has 17.
# All fields are required (no defaults) so Claude always answers each one.

class PhotoFields(BaseModel):
    """Only what a photo can show. 8 nullable fields."""

    type: Optional[Literal["watch", "clock"]]
    brand: Optional[str]
    strap_type: Optional[str]
    strap_color: Optional[str]
    case_color: Optional[str]
    manufacturer_sku: Optional[str]
    dial_color: Optional[str]
    index_type: Optional[str]
    uncertain: list[str]
    notes: str


class SeenItem(BaseModel):
    """One item in a photo. No nullables ("" = can't tell), so a list of
    them stays far under the API's limit on nullable fields."""

    position: int
    x: float            # centre of this item as a fraction of the photo's width (0 = left edge), 0 if unknown
    y: float            # centre as a fraction of the photo's height (0 = top edge), 0 if unknown
    type: Literal["", "watch", "clock"]
    strap_type: str
    strap_color: str
    case_color: str
    dial_color: str
    index_type: str
    diameter_mm: int    # rough case diameter in mm judged from the photo, 0 if you can't tell
    manufacturer_sku: str
    barcode_digits: str
    uncertain: list[str]
    notes: str


class PhotoBatch(BaseModel):
    brand: str
    count: int
    count_sure: bool
    items: list[SeenItem]
    notes: str


class ReceiptLineRead(BaseModel):
    name: str            # item text exactly as printed, joined across wrapped lines
    qty: int
    unit_price: float
    line_total: float


class PaymentRead(BaseModel):
    method: str          # as printed: Tunai, QRIS, Debit BCA …
    amount: float


class ReceiptRead(BaseModel):
    """No nullables: "" / 0 mean not on the receipt."""

    is_receipt: bool
    store: str
    receipt_no: str
    date: str            # YYYY-MM-DD
    time: str            # HH:MM
    customer: str
    cashier: str
    lines: list[ReceiptLineRead]
    subtotal: float
    discount: float
    grand_total: float
    payments: list[PaymentRead]
    handwritten: str     # pen marks added on the paper
    notes: str


RECEIPT_SYSTEM = """You copy sales receipts from a watch shop in Indonesia into structured fields. \
Copy, don't interpret: product matching, cost and profit are worked out later by code.

- is_receipt: false if the photo isn't a sales receipt / nota (then leave the rest empty).
- store: the shop name printed at the top.
- receipt_no: the transaction number (e.g. 2026082900001). "" if none.
- date: YYYY-MM-DD. Indonesian months: Jan, Feb, Mar, Apr, Mei, Jun, Jul, Agu/Agt, Sep, Okt, Nov, Des. time: HH:MM (24 h).
- customer: after "Pelanggan" exactly as printed. cashier: after "Karyawan"/"Kasir".
- lines: one per item. name: the item text exactly as printed, joined into one line if it wraps \
(e.g. "AC 2682 MS ROSE GOLD Bd ROSE GOLD Dial WHT. L - DTMO"); keep codes like "- DTMO" at the end. \
qty and unit_price from the "1 x Rp1.000.000" line; line_total from the right column.
- Amounts are Rupiah as plain numbers: Rp1.000.000 -> 1000000 (dots are thousands separators).
- discount: any discount line (Diskon/Potongan) as a positive number, else 0.
- payments: each payment line with its amount, method as printed ("Tunai" means cash). \
Leave out "Kembali"/change lines.
- handwritten: pen writing added on the receipt (numbers, codes), exactly as written; "" if none. \
Don't use it for any other field.
- notes: anything unclear (a digit you can't read, a torn edge), one short line. "Cetak Ulang" means a reprint: say so.
"""


@dataclass
class PhotoResult:
    count: int
    count_sure: bool
    items: list[ItemFields]
    notes: str


_TEXT_FIELDS = ("brand", "strap_type", "strap_color", "case_color", "gender", "dial_color", "index_type",
                "crown_color", "ref_code", "manufacturer_sku", "category", "photo_dial_color",
                "photo_index_type", "reference_choice", "barcode", "notes")
_NUMBER_FIELDS = ("supplied_price", "selling_price", "cost_price")


class CorrectionFields(BaseModel):
    """Every field, no nullables: \"\" (or 0 for numbers) means not set."""

    type: Literal["", "watch", "clock"]
    brand: str
    strap_type: str
    strap_color: str
    case_color: str
    gender: str
    dial_color: str
    index_type: str
    crown_color: str
    ref_code: str
    manufacturer_sku: str
    supplied_price: float
    selling_price: float
    cost_price: float
    quantity: int
    category: str
    photo_dial_color: str
    photo_index_type: str
    reference_choice: str
    barcode: str
    uncertain: list[str]
    notes: str

    @classmethod
    def from_item(cls, f: ItemFields) -> "CorrectionFields":
        d = f.model_dump()
        out = {k: (d[k] or "") for k in _TEXT_FIELDS}
        out.update({k: (d[k] or 0) for k in _NUMBER_FIELDS})
        return cls(**out, type=d["type"] or "", quantity=d["quantity"] or 0, uncertain=d["uncertain"])

    def to_item(self) -> ItemFields:
        d = self.model_dump()
        out = {k: (d[k].strip() or None) for k in _TEXT_FIELDS}
        out.update({k: (d[k] or None) for k in _NUMBER_FIELDS})
        return ItemFields(**out, type=d["type"] or None, quantity=d["quantity"] or None, uncertain=d["uncertain"])


class Vision:
    def __init__(self, catalog: Catalog, model: str, client: anthropic.Anthropic | None = None):
        self.catalog = catalog
        self.model = model
        self.client = client or anthropic.Anthropic()

    def _parse(self, content: list, effort: str, schema: type[BaseModel], system: str | None = None):
        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=[{"type": "text", "text": system or _system(self.catalog),
                         "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": content}],
                output_format=schema,
                output_config=_effort_config(effort),
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as e:
            raise VisionError("Claude is rate-limited right now, try again in a minute.") from e
        except anthropic.APIConnectionError as e:
            raise VisionError("Couldn't reach Claude (network).") from e
        except anthropic.APIStatusError as e:
            log.exception("Claude API error")
            raise VisionError(f"Claude API error {e.status_code}.") from e

        if response.stop_reason == "refusal":
            raise VisionError("Claude declined to read this photo.")
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise VisionError("Claude's answer was incomplete.")
        return response.parsed_output

    def propose_items(self, images: list[tuple[bytes, str]], caption: str | None) -> PhotoResult:
        """All items in the photo(s), left to right. One item -> a list of one."""
        content: list = []
        for data, media_type in images:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": media_type,
                "data": base64.standard_b64encode(data).decode("ascii")}})
        text = "Count the items in the photo and fill in each one's fields. Use \"\" for anything you can't tell."
        if caption:
            text += f"\nStaff caption (may name the brand / model / price): {caption}"
        content.append({"type": "text", "text": text})
        batch: PhotoBatch = self._parse(content, effort="medium", schema=PhotoBatch)
        rename = {"dial_color": "photo_dial_color", "index_type": "photo_index_type"}
        items = []
        for it in sorted(batch.items, key=lambda x: x.position):
            items.append(ItemFields(
                type=it.type or None, brand=batch.brand or None, strap_type=it.strap_type or None,
                strap_color=it.strap_color or None, case_color=it.case_color or None,
                manufacturer_sku=it.manufacturer_sku or None, photo_dial_color=it.dial_color or None,
                photo_index_type=it.index_type or None, notes=it.notes or None,
                barcode=re.sub(r"\D", "", it.barcode_digits) or None,
                photo_size_mm=it.diameter_mm if 15 <= it.diameter_mm <= 60 else None,
                photo_x=it.x if 0 < it.x <= 1 else None, photo_y=it.y if 0 < it.y <= 1 else None,
                uncertain=[rename.get(u, u) for u in it.uncertain if u not in NOT_FROM_PHOTO]))
        return PhotoResult(count=max(batch.count, len(items)), count_sure=batch.count_sure and batch.count == len(items),
                           items=items or [ItemFields(notes="No item recognised in the photo.")],
                           notes=batch.notes)

    def read_receipt(self, images: list[tuple[bytes, str]], caption: str | None) -> "ReceiptRead":
        """Copy a sales receipt (POS printout or handwritten nota) into fields.
        Matching the products, cost and profit are done in code (sales.py)."""
        content: list = []
        for data, media_type in images:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": media_type,
                "data": base64.standard_b64encode(data).decode("ascii")}})
        text = "Copy this sales receipt."
        if caption:
            text += f"\nStaff caption: {caption}"
        content.append({"type": "text", "text": text})
        return self._parse(content, effort="medium", schema=ReceiptRead, system=RECEIPT_SYSTEM)

    def propose(self, images: list[tuple[bytes, str]], caption: str | None) -> ItemFields:
        """images: (bytes, media_type) pairs, all of the same item."""
        content: list = []
        for data, media_type in images:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": media_type,
                "data": base64.standard_b64encode(data).decode("ascii")}})
        text = "Fill in this item's fields."
        if caption:
            text += f"\nStaff caption (may name the brand): {caption}"
        content.append({"type": "text", "text": text})

        photo: PhotoFields = self._parse(content, effort="medium", schema=PhotoFields)
        # PhotoFields has no gender/price/qty/ref fields, so those can't come from
        # the photo; also drop them from `uncertain` in case Claude lists them.
        data = photo.model_dump()
        # Seen dial/index are info, not the import's descriptor columns.
        data["photo_dial_color"] = data.pop("dial_color")
        data["photo_index_type"] = data.pop("index_type")
        rename = {"dial_color": "photo_dial_color", "index_type": "photo_index_type"}
        data["uncertain"] = [rename.get(u, u) for u in data["uncertain"] if u not in NOT_FROM_PHOTO]
        data["notes"] = data["notes"] or None
        return ItemFields(**data)

    def correct(self, current: ItemFields, message: str) -> ItemFields:
        """Apply a staff correction like "it's rubber, not leather, and ladies"."""
        text = (
            "Here are an item's current fields as JSON (\"\" or 0 means not set):\n"
            f"{json.dumps(CorrectionFields.from_item(current).model_dump(), ensure_ascii=False)}\n\n"
            f"Staff wrote this correction: {message!r}\n\n"
            "Return the full updated fields. Change only what the correction asks for and keep "
            "everything else exactly as it is. Staff may set any field here, including gender, "
            "prices (in Rupiah: 950k = 950000, 1,2jt = 1200000), quantity, ref_code, and the "
            "dial/index/crown descriptor fields. Remove a field from `uncertain` once staff confirm "
            "or change it. Use \"\" (or 0) to clear a field."
        )
        fields: CorrectionFields = self._parse([{"type": "text", "text": text}], effort="low", schema=CorrectionFields)
        return fields.to_item()
