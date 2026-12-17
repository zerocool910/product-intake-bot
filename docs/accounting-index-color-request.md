# Request for accounting: index colour as part of the Unique Descriptor

Paste to the accounting session. Owner request, 2026-12-17: "For index also
make it colour, not only type of indexes."

## Today
Descriptor order is bezel → dial → index → crown. `index` is only a **type**
(`index_type`: Numeral / Baton / Roman / Arabic), name `idxBTN`, SKU `idxBTN`.
There is no way to say the index markers are rose gold, so the bot rejects
`index RG` (a colour). Seen on AC 2744BFR: `Bz Blk index RG`.

## Wanted
The index segment can carry a **type**, a **colour**, or **both**:

| Caption | Name segment | SKU segment |
|---|---|---|
| `index Baton` | `idxBTN` | `idxBTN` (unchanged) |
| `index RG` | `idxRSG` | `idx20` |
| `index Baton RG` | `idxBTN-RSG`* | `idxBTN20` |

\* Proposed spelling; accounting to confirm so name and SKU stay unambiguous
(type codes are letters, colour code numbers are digits in the SKU, so
`idxBTN20` parses cleanly; in the name use a hyphen or fixed 3+3 letters).

Rules to keep: cumulative order stays dial → index → crown (an index segment,
whatever it holds, needs a dial; a crown needs an index segment); bezel stays
standalone. Watches differing only by index colour must import as separate
products, like the bezel case.

## Accounting changes
1. Optional import column **`index_color`** (colour name, same lookup as the
   other colour columns), no Product column unless you already store the
   descriptor parts; same "can't be given without dial" rule as `index_type`.
2. `ProductNamingService::buildDescriptor` (name + numeric SKU) accepts
   index type and/or colour; `index_type` becomes optional when `index_color`
   is given.
3. `ProductImportService` + `docs/product-import-template.md` (column table,
   Unique Descriptor section, order rules); keep the existing no-colour
   output byte-identical so old SKUs don't change.
4. Tests: type only (unchanged), colour only, both, colour without dial
   (error), crown without an index segment (error).

## Bot side (after accounting confirms the spelling and commit)
Add `index_color` to `ItemFields`, `IMPORT_COLUMNS`/audit columns and
`review()` (CLAUDE.md: mirror `docs/accounting-import-columns.md` first),
`naming.py` descriptor/SKU, the caption parser (`index [type] [colour]`) and
tests. Nothing is changed in the bot yet, on purpose: a name or SKU the bot
invents here would not match what accounting generates on import.
