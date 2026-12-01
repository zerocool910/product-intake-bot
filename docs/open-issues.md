# Open issues (parked)

Unresolved items that need work outside this bot, mostly on the accounting
side (zerocool910/globaltimecollection-accounting). When one is resolved,
note the accounting commit, update the mirrors the item names and move it
to "Resolved" at the bottom.

## 1. Barcode in accounting

**Status:** parked, request drafted (2026-11-28), not sent to the accounting session yet.
**Owner decision (2026-12-01):** barcode is **not unique**; duplicates are warned about, never blocked.

The bot records a barcode per receipt line in its own `barcode` column
(since `4839b55`): decoded from the photos, typed by staff, or blank.
Accounting (checked at `a0ddb78`) has no barcode on products, and
`/products-import` doesn't read the column, so today it lives only in the sheet.

Needed in accounting:
- Nullable `barcode` on products (string, up to 40), indexed, **not
  unique**, editable on the product screen.
- `/products-import` reads the optional `barcode` column (as text, keep
  leading zeros):
  - a new product gets the barcode;
  - restock: fill it if the product has none; if it has a different one,
    keep the existing value, import the restock anyway and warn;
  - the same barcode already on another product (different SKU): import
    and warn, naming both SKUs;
  - a blank barcode never clears one.
- Optional: `barcode` in GET `/api/intake/products` results, and
  `?barcode=<code>` exact lookup.

Then on the bot side: add `barcode` to `docs/accounting-import-columns.md`
as an import column. If the lookup exists, use it to match a scanned
barcode to an existing product and for `cek <barcode>`.

Request to paste into the accounting session:

> Request from the product-intake bot: add a barcode to products and to
> /products-import. The bot (commit 4839b55) writes a `barcode` column in
> every month tab, after the import columns: EAN/UPC digits (check digit
> verified) or another 4–40 character code, or blank (normal, must not fail
> the row). It's plain text, so read it as a string and keep leading zeros.
> 1. Add a nullable `barcode` (string, up to 40) to products, indexed,
> NOT unique (owner decision), editable on the product screen.
> 2. /products-import: read the optional `barcode` column. New product: save
> it. Restock: fill it if empty; if the product has a DIFFERENT barcode, keep
> the existing one, import the restock and report a warning. If the barcode
> is already on another product, import and warn, naming both SKUs. Blank
> never clears. Add it to docs/product-import-template.md.
> 3. Optional: include `barcode` in GET /api/intake/products, and add
> `?barcode=<code>` (exact match, same auth and shape).
> Send me the commit hash when done.

## 2. Purchase invoice made from receipts

**Status:** open on the accounting side.

Each bot row imports as a dated goods receipt (a Purchase, since `8855f72`).
The owner's rule is that the purchase invoice is made **from** those
receipts, so stock is not counted twice. Accounting has no "invoice from
receipts" flow yet: entering the supplier invoice as a normal purchase
would add the stock a second time.

## 3. AC/EXP/CA clocks have no generated SKU (low priority)

**Status:** open, kept just in case (owner, 2026-12-01).

Today only Seiko has clocks, and Seiko clocks use the manufacturer SKU, so
this doesn't come up. The bot still accepts a clock for any brand (`JD` /
"clock" in the caption), on purpose. If AC/EXP/CA ever sell clocks,
accounting has no generated-SKU pattern for them (known since 2026-11-04),
so they would need `manufacturer_sku` typed by hand until it does.

## Resolved

(none yet)
