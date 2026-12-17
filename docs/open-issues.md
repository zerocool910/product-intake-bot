# Open issues (parked)

Unresolved items that need work outside this bot, mostly on the accounting
side (zerocool910/globaltimecollection-accounting). When one is resolved,
note the accounting commit, update the mirrors the item names and move it
to "Resolved" at the bottom.

## 1. Sales: unit cost from accounting

**Status:** open, accounting side (2026-12-01).

The bot logs sales with gross profit (`Sales YYYY-MM` tabs, Profit tab,
`laba`). Accounting snapshots `average_cost` as each sale item's cost, but
`GET /api/intake/products` returns no cost, so the bot falls back to its own
intake HBB or an estimate from the tag cipher. Ask accounting to add
`average_cost` (and `cost_price` for untracked products) to that response;
the bot reads `average_cost` already and then prefers it.

## 2. Sales entered twice (bot and accounting)

**Status:** open, decide with the owner.

Accounting records sales in its own form (stock out, payments, MDR). The
bot's sales rows are not imported anywhere yet, so a sale logged in the bot
must still be entered in accounting. Options: a `/sales-import` in
accounting that reads the bot's Sales tab (sale_id as the dedupe key, like
intake_id), or keep the bot as a profit view only.

## 3. Foreign-currency channels

**Status:** open.

CTWA (Malaysia) and Shopee MY / SG / PH settle in MYR / SGD / PHP. The bot
takes prices in Rupiah only, so staff must type the IDR amount for those
sales; accounting's FX gain is not reflected in the bot's profit.

## 4. Purchase invoice made from receipts

**Status:** open on the accounting side.

Each bot row imports as a dated goods receipt (a Purchase, since `8855f72`).
The owner's rule is that the purchase invoice is made **from** those
receipts, so stock is not counted twice. Accounting has no "invoice from
receipts" flow yet: entering the supplier invoice as a normal purchase
would add the stock a second time.

## 5. AC/EXP/CA clocks have no generated SKU (low priority)

**Status:** open, kept just in case (owner, 2026-12-01).

Today only Seiko has clocks, and Seiko clocks use the manufacturer SKU, so
this doesn't come up. The bot still accepts a clock for any brand (`JD` /
"clock" in the caption), on purpose. If AC/EXP/CA ever sell clocks,
accounting has no generated-SKU pattern for them (known since 2026-11-04),
so they would need `manufacturer_sku` typed by hand until it does.

## Resolved

- **Barcode in accounting** (resolved 2026-12-01, accounting `3b64937`).
  `Product.barcode` (indexed, not unique), read by `/products-import`
  (fills blanks, never overwrites, clashes are warnings), and
  `GET /api/intake/products?barcode=`. Bot side: `barcode` is an import
  column in `docs/accounting-import-columns.md`, the bot warns when a
  barcode is already on another SKU, and `cek <barcode>` looks it up.
- **Bezel (Bz) as a Unique Descriptor** (resolved 2026-12-17, accounting `e7b8822`).
  Order bezel → dial → index → crown; name `bzBLK-diWHT`, SKU `bz02di01`;
  optional `bezel_color` import column; watches differing only by bezel
  import as separate products. Bot side: `bezel_color` is an imported
  column (kept at the end of the tab), the "accounting can't tell these
  apart" warning is gone.
- **Index colour in the Unique Descriptor** (resolved 2026-12-17, accounting `b7e4b25`).
  Optional `index_color` import column; the index segment holds a type, a
  colour or both (`idxBTN`, `idxRSG`, `idxBTN-RSG`; SKU `idxBTN20`). Bot side:
  `index_color` is an imported column (end of the tab, after `bezel_color`),
  caption `index [type] [colour]`, naming/SKU/review mirror accounting.
- **Lookup tables follow the accounting DB** (resolved 2026-12-17, accounting `43ea325`).
  `GET /api/intake/lookups` and `php artisan lookups:export` (`docs/lookup-tables.yaml`) expose strap types,
  colours, index types and genders. Bot side: `scripts/sync_codes.py --api | --file …` diffs and (with
  `--write`) rewrites those sections of `config/codes.yaml`; the dry run exits 1 on drift. Brands are not in
  the endpoint, so they stay on `check_accounting_seeders.py`.
- **Crown stands alone** (resolved 2026-12-17, accounting `056dabc`). `crown_color` no longer needs a dial or
  an index (`crRSG` / `cr20`, `bzBLK-crRSG` / `bz02cr20`); the index segment still needs a dial. Bot side:
  the crown-needs-index check is gone from `naming.py` and the caption parser; mirror updated.
