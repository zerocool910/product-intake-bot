# Open issues (parked)

Unresolved items that need work outside this bot, mostly on the accounting
side (zerocool910/globaltimecollection-accounting). When one is resolved,
note the accounting commit, update the mirrors the item names and move it
to "Resolved" at the bottom.

## 1. Purchase invoice made from receipts

**Status:** open on the accounting side.

Each bot row imports as a dated goods receipt (a Purchase, since `8855f72`).
The owner's rule is that the purchase invoice is made **from** those
receipts, so stock is not counted twice. Accounting has no "invoice from
receipts" flow yet: entering the supplier invoice as a normal purchase
would add the stock a second time.

## 2. AC/EXP/CA clocks have no generated SKU (low priority)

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
