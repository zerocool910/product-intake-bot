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

## 6. Bezel (Bz) as a Unique Descriptor

**Status:** open, accounting side (2026-12-16).

The owner added the bezel colour as a Unique Descriptor of the HIGHEST order:
bezel → dial → index → crown (caption: `Bz Blk`). The bot parses it, keeps it in
`ItemFields.bezel_color`, previews it (name `bzBLK`, SKU `bz{colour number}`,
same shape as `di…`) and writes it to the bot-only column `bezel_color`.
Accounting has no bezel field, so `/products-import` ignores it: two watches
that differ only by bezel would import as ONE product. The bot therefore flags
such a clash and keeps Confirm off. Needed in accounting: a `bezel_color`
import column, the `bz` part first in the generated name and SKU, and the
naming convention doc updated. Then: move `bezel_color` into `IMPORT_COLUMNS`,
update `docs/accounting-import-columns.md`, `review()` and the seeder check,
and drop the clash warning's "accounting can't tell" wording. The `bz{Code}` /
`bz{number}` format above is the bot's proposal; accounting decides the final one.

## Resolved

- **Barcode in accounting** (resolved 2026-12-01, accounting `3b64937`).
  `Product.barcode` (indexed, not unique), read by `/products-import`
  (fills blanks, never overwrites, clashes are warnings), and
  `GET /api/intake/products?barcode=`. Bot side: `barcode` is an import
  column in `docs/accounting-import-columns.md`, the bot warns when a
  barcode is already on another SKU, and `cek <barcode>` looks it up.
