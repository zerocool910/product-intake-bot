# Accounting import columns (mirror)

**Source of truth:** `globaltimecollection-accounting/docs/product-import-template.md`
and `app/Services/ProductImportService.php` (checked at `056dabc`)
(the `/products-import` Excel importer). This is a copy so this repo is
self-contained. If the accounting side changes, update this file,
`IMPORT_COLUMNS` in `intake_bot/item.py`, and `review()` in the same file.

One row per product; the first row is headers (case-insensitive, spaces or
underscores both work). The accounting app generates the printed name, SKU,
and cost/selling price from these columns. They are not typed in directly.

| Column | Required | Notes |
|---|---|---|
| `type` | Always | `watch` or `clock`. |
| `brand` | Always | Must match a brand already in Brands (case-insensitive). |
| `strap_type` | Watch only | Must match a Strap Type name. |
| `strap_color` | Watch only | Must match a Color name. |
| `case_color` | Always | Must match a Color name. |
| `gender` | Watch only | `G`/`L`/`A`/`G/L` or `Gents`/`Ladies`/`All`/`Gents/Ladies`. |
| `bezel_color` | No | Since `e7b8822`. Color name. Highest-order Unique Descriptor field; stands on its own (no `dial_color` needed). |
| `dial_color` | No | Color name. Start of the cumulative part of the Unique Descriptor (after the bezel). |
| `index_type` | No | Index Type name. The index segment needs `dial_color` first; `index_type` and `index_color` are not required together, either alone is enough. |
| `index_color` | No | Since `b7e4b25`. Color name (same lookup as the other colour columns). Lets the index segment carry a colour (e.g. Rose Gold markers), alone or with `index_type`. |
| `crown_color` | No | Since `056dabc`. Color name. Stands on its own, like `bezel_color`; no `dial_color` or index needed. |
| `ref_code` | Only for AC/Expedition/Christophe Arden | Owner-invented reference number (e.g. `AE1200`). |
| `manufacturer_sku` | Every other brand | Used directly as `Kode Barang`, e.g. `SRPD53K1`. |
| `supplied_price` | Unless the brand is SALE-only | HLB for a List-scheme brand, HBB for a Nett-scheme brand. |
| `selling_price` | SALE-only brands only | No formula, set by hand. |
| `cost_price` | No | SALE-only brands; optional unit cost if `quantity` seeds opening stock. |
| `quantity` | No | Opening stock quantity (default 0), recorded as a real Purchase. |
| `category` | No | Must match a Product Category name if given. |
| `barcode` | No | Since `3b64937`. EAN-8/UPC-A/EAN-13/GTIN-14 digits or another 4–40 uppercase code; blank = none (not an error). Read as text. See "Barcode" below. |

Rows are imported independently: a bad row is skipped and reported, and
doesn't block the rest.

**SKUs must be new** (since `dc919ae`): a row is rejected if its SKU (the
manufacturer SKU, or the generated AC/EXP/CA SKU) already exists in
accounting or appears earlier in the same file. Restocks of existing items
are recorded as stock receipts in accounting, not imported again.

Known gaps on the accounting side (as of 2026-11-04): AC/EXP/CA **clocks**
have no generated-SKU pattern yet, so they need `manufacturer_sku` set by
hand.

## Barcode (since accounting `3b64937`)

`Product.barcode` is indexed but **not unique** (AC/EXP/CA colour variants
can share a supplier barcode). New product: saved as given. Restock: fills
a blank; the same value is a no-op; a different one keeps the existing
value, imports anyway and is reported as a warning. A blank never clears
one. A barcode newly saved onto a product while it's already on another
SKU imports with a warning naming both. Warnings are reported next to
created / restocked / skipped / failed.

The bot writes `barcode` as the **last** column of the month tab (after its
own columns): the importer matches headers by name, and keeping it last
lets old tabs extend their header in place. It also warns staff before
saving when the barcode is already on another SKU (API `?barcode=`).

## Bezel (since accounting `e7b8822`)

Unique Descriptor order is now **bezel → dial → index → crown**. The bezel
stands alone; dial → index → crown stay cumulative. Name form
`bzBLK-diWHT…`; AC/EXP/CA SKU form `bz02di01…`. There is no `Product`
column for it: like dial / index / crown it lives only in the generated
`sku` / `name`, so two watches differing only by bezel get distinct SKUs
and import as separate products.

The bot writes `bezel_color` after `barcode` at the end of the month tab
(its position doesn't matter to the importer, which matches headers by
name; the end keeps old tabs extendable in place).

## Index colour (since accounting `b7e4b25`)

The index segment of the Unique Descriptor holds a type, a colour, or both.
Name: `idxBTN`, `idxRSG`, `idxBTN-RSG`; AC/EXP/CA SKU: `idxBTN`, `idx20`,
`idxBTN20` (type code letters, then the colour number). Type only is
byte-identical to before. Watches differing only by index colour are separate
products. Caption: `index Baton`, `index RG`, `index Baton RG`. The bot writes
`index_color` after `bezel_color` at the end of the month tab.

## Crown stands alone (since accounting `056dabc`)

`crown_color` no longer needs a dial or an index. Order stays bezel → dial →
index → crown: crown only `crRSG` / `cr20`; bezel + crown `bzBLK-crRSG` /
`bz02cr20`; bezel + dial + crown `bzBLK-diBLK-crRSG` / `bz02di02cr20`. The
index segment still needs a dial. Existing combinations are unchanged.

## Read by the importer since accounting `8855f72`

- `intake_id`: stored on the Purchase the row creates. A row whose
  `intake_id` was already imported is **skipped** ("already imported"), so
  re-importing a whole month tab only adds new rows.
- `receipt_date` (`YYYY-MM-DD`, Asia/Jakarta): the Purchase's date. A row
  dated **today is skipped** ("day not closed yet"). The bot writes it as
  plain text; if someone retypes a date by hand in Sheets it may turn into
  a date cell and fail the strict format check.
- A SKU that already exists is a **restock**: another dated Purchase on the
  existing product, not an error. The importer reports
  created / restocked / skipped / failed.

## What this bot adds

How the bot fills the import columns (owner decisions, 2026-11-19):

- `cost_price`: HBB calculated from `supplied_price` for List/Nett brands
  (accounting recalculates the same value and ignores the column for them);
  the typed cost, if any, for SALE brands.
- `quantity`: what staff type (`1pcs`, `qty 2`, `x2`), otherwise **1**.
  Each row is a **goods receipt**. The purchase invoice is made from
  receipts in accounting, so stock isn't counted twice. The same SKU can
  appear on several rows (one per delivery).
- `dial_color` / `index_type`: left empty unless the item would print the
  same name as a row already in the sheet. For AC/EXP/CA the bot then fills
  them from what Claude saw (dial first, index only if the dial matches
  too). Filling them always adds a descriptor to the name and SKU, so they
  are never filled "just for information".

Bot-only columns after the import columns (the importer ignores them):
`intake_id`, `logged_by`, `logged_at`, `photos`, `preview_name`,
`preview_sku`, `notes`, `photo_dial_color`, `photo_index_type` (what
Claude saw). `receipt_date` and `intake_id` are read by the importer (above),
and so is `barcode`, which comes last. The importer only reads the workbook's **active** tab, so
select the month tab (e.g. `Intake 2026-11`) before downloading.

The bot also writes hover notes on the `Intake` header cells and a
**Legend** tab explaining every column, with sample rows generated by the
same code (`LEGEND` and `sample_rows()` in `intake_bot/item.py`).
