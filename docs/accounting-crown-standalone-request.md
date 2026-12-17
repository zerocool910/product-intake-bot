# Request for accounting: the crown colour can stand alone

Owner request, 2026-12-17. Seen on AC 9361LH: `RB blk Bd blk Bz blk crown rg`,
a different watch from the plain AC9361LHRB02C02L received earlier the same day;
the only things telling them apart are the black bezel and the rose-gold crown.

## Today
Order is bezel → dial → index segment → crown. Only the bezel stands alone; the
crown needs a dial colour and an index (type and/or colour) before it
(`ProductNamingService::buildDescriptor` throws "cannot skip the index to add a
crown color"). So `bezel + crown` with no dial/index can't be named, and the bot
blocks it.

## Wanted
`crown_color` may be given without `dial_color` / `index_type` / `index_color`,
the way `bezel_color` already can. Fixed order stays bezel → dial → index → crown,
so output is unambiguous:

| Given | Name | SKU |
|---|---|---|
| crown only | `crRSG` | `cr20` |
| bezel + crown | `bzBLK-crRSG` | `bz02cr20` |
| bezel + dial + crown | `bzBLK-diBLK-crRSG` | `bz02di02cr20` |

Every combination that already works must stay byte-identical (dial → index →
crown chains, bezel alone, type-only index, etc.), so existing SKUs don't change.
Not asked for: dial or index standing alone (dial already can, as the first step
of the chain; the index segment still needs a dial).

## Accounting changes
1. `ProductNamingService::buildDescriptor`: drop the "crown needs the index" and
   "crown needs the dial" rejections; emit `cr…` after whatever precedes it.
2. `ProductImportService` + `docs/product-import-template.md`: update the
   `crown_color` row and the Unique Descriptor section (crown can stand alone).
3. Tests: crown only; bezel + crown; bezel + dial + crown; plus the existing
   chains unchanged. Two watches differing only by crown import as separate products.

## Bot side (after you confirm the spelling and commit)
Remove the crown-needs-index check in `naming.py` and `structured.py`, mirror
`docs/accounting-import-columns.md`, update the tests. Nothing changed yet.
