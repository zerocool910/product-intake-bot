# product-intake-bot

A Telegram bot for logging new stock. Staff photograph an item and type
the brand and price. Claude reads the photo and proposes the catalog
attributes. Staff confirm or correct in plain words, and the row lands in a
Google Sheet in exactly the column shape the accounting app's
`/products-import` expects.

- What it does and why: [`docs/product-intake-bot-spec.md`](docs/product-intake-bot-spec.md)
- Output columns: [`docs/accounting-import-columns.md`](docs/accounting-import-columns.md)
- Parked / unresolved items (mostly accounting side): [`docs/open-issues.md`](docs/open-issues.md)
- Rules it implements: [`docs/product-naming-convention.md`](docs/product-naming-convention.md),
  [`docs/brand-pricing-reference.md`](docs/brand-pricing-reference.md)

## Using it (staff)

1. Send `/start` (or any message). The bot says hi and asks what to do:
   **📦 1. Intake**, **🧾 2. Sales** or **🧰 3. Other tasks** (tap, or type 1 / 2 / 3).
2. **Intake** opens a receiving session. Send one photo per item as below.
   A photo sent with no session open asks "Start intake & use it?".
3. **✅ Confirm only stages** an item; nothing is written to the sheet during the
   session. Tap **⏹ End intake** (kept at the bottom of the chat) or send `/end`.
   If items are still unconfirmed, the bot lists them first: show them,
   discard them and end, or keep receiving.
   End intake then writes all staged items in one go (if the sheet can't be
   reached, the session stays open and nothing is lost: tap End again). At
   20:00 the bot reminds anyone whose session still has staged items.
   **📋 Recap** (or `rekap`, `/rekap`) lists what's staged so far: items,
   pieces, HBB / HJB totals, ids, and anything not confirmed yet.
4. You get an **intake summary**: items, pieces, new vs restock, value at
   cost (HBB) and list (HJB), cancelled, and which sheet tab to import.

**Check a SKU or model (any time):** `cek SRPD53K1` or `cek AC 5014` (also
`/cek`, or via 🧰 Other tasks). Shows whether it's in accounting with its
stock (every variant for an AC/EXP/CA model) and what the bot has
received for it. Read-only.

**Undo a save:** `revoke <id>` (or `batal <id>`, `/revoke <id>`) with the id
from the confirmation: a group id (`20261125-8a6b15`) revokes the whole
group, `20261125-8a6b15-3` one watch of it, a single item id that item.
The bot lists what will change and asks first. A new line is removed; an
"Add qty" is taken off the line it went into; a "Replace" puts the
replaced line back. Rows from an earlier day may already be in
accounting: the bot warns, and those must be fixed there too.

### Each item

Send one photo, or an album with the item, tag and box, with a caption like:

```
Seiko 1.250.000 sku SRPD53K1 G ss silver bd silver 1pcs
AC 950k ref 1007 L leather black bd rose gold qty 2
Bonia 400rb Ladies sku BNB10123
Seiko JD 250k sku QXA756W        (JD or "clock" = a clock)
```

- **Several watches in one photo** (e.g. all colours of one model): one
  caption for all, with the **total pieces as a checker**:
  `Ac 5014 / semua warna 2.000.000 / 5 pcs`. Each watch becomes its own
  line (1 pc each). The bot lists them 1, 2, 3 … left to right; fix one by
  number (`3 dial black`, `2 qty 3`, `hapus 5`) or all (`semua L`). It won't
  save until the pieces match the caption total, or staff confirm the count.
  Gender is proposed from the model's existing products, else asked once.
  For AC/EXP/CA the model number after the brand is the ref (`Ac 5014`).
- **Fixed caption pattern for AC / EXP / CA** (recommended; every word is checked, nothing guessed):
  ```
  AC 6141MD
  1 pcs SS Silver Bd Silver dial White G 1.900.000
  1 pcs SS Black Bd Rose Gold G 2.100.000
  ```
  Header = brand + model; then one line per variant: qty pcs, strap type, strap colour, `Bd`, case
  colour, dial / crown / index if it tells watches apart, gender, price. A line the bot can't read
  fully is rejected with the reason before the photo is read. The caption's values always win; the
  photo is only checked against them (colour differences are shown as warnings; the pieces in the
  caption must equal the watches seen, else Confirm waits for you). Descriptor order: `Bz` bezel (stands alone) → `dial <colour>` (short: `di`) → `index <type: Numeral/Baton/Roman/Arabic> and/or <colour>` (e.g. `index Baton RG`, name `idxBTN-RSG`, SKU `idxBTN20`) → `crown <colour>`; an index segment needs a dial; bezel and crown stand alone (accounting `056dabc`) (accounting's cumulative rule, checked in the caption). `Bz` (bezel) is the highest-order identifier (accounting `e7b8822`): it goes first in the name (`bzBLK-…`) and SKU (`bz02…`). For `SC` (steel + ceramic) and `SM` (steel + mica) the strap colour is the ceramic / mica colour (owner, 2026-12), e.g. `1pcs SC Pink Bd RG dial Pink …`. Colours / materials: `/colors` and `/straps` list them as `CODE — Name` (➕ = added in the bot); `/addcolor RHD Rhodium [number]`, `/addstrap TI Titanium Mesh` add one (stored in `DATA_DIR/extra_codes.yaml`, survives updates), `/delcolor` / `/delstrap` remove an added one. Accounting must have the same name or the row won't import; once it does, put it in `config/codes.yaml` (which then wins). Keeping `config/codes.yaml` in step with accounting's admin-edited tables: `python scripts/sync_codes.py --api` (reads `/api/intake/lookups` with the token in `.env`) or `--file …/docs/lookup-tables.yaml`; dry run prints the drift (exit 1), `--write` applies it, then `python -m pytest` and commit. Strap types: every one in `config/codes.yaml` works by its code or name (a new strap added there, mirroring accounting, is accepted at once); extra spellings (Kombi, SS ceramic, karet, canvas, RG …) live in `config/shorthand.yaml`. A bare `new product` line is
  accepted and ignored: the product master decides new or restock.
- **Caption check**: colour lines match the strap/bracelet colour first, then the case; two colours in one
  line (`Black Rose Gold`) mean one watch with both. The summary shows each watch's caption line and a
  `Caption check` row; a caption line no watch used (or a colour it can't read) is flagged and blocks Confirm.
- **Caption pattern decides**: a model named **once** (`AC 5014` then colour lines) groups the
  watches; the model **repeated at the start of several lines** means one watch per line.
- **One caption line per watch, top to bottom**: when the photo has the same
  model in several dials and genders, write a line each, in the order the
  watches sit (stack top to bottom, row left to right):
  ```
  AC 1007LD dial black L 950.000
  AC 1007LD dial black G 950.000
  AC 1007LD dial silver L 950.000
  AC 1007LD dial silver G 950.000
  ```
  The caption always wins. The bot also estimates each watch's case
  diameter from the photo (`≈42 mm`, rough: bigger = Gents, smaller =
  Ladies) and uses it two ways: it warns when a Gents line lands on a
  smaller watch than a Ladies line (`tukar 1 2` swaps their gender, price
  and quantity), and when no gender is given it proposes one by size,
  marked ❓ and never confirmed without a reply (`1 G` / `1 L`).
- **Different price / gender per colour** in one photo: one caption line
  per colour, starting with the colour:
  ```
  AC 1044
  Silver 980.000 L
  Full black 1.180.000 G
  Rose Gold 1.180.000 L
  ```
  A colour line applies to watches with that case colour; `Full <colour>`
  to bracelet and case both that colour (wins over a plain colour line);
  `Two tone` / `Kombi` to two-tone bracelets. Several colours on one line:
  `Gold / Rose Gold 1.900.000 L` (small typos like `Rose Golf` are corrected
  and shown). A number that isn't a valid price is flagged, never guessed.
  Fix several at once: `1,3 1.900.000`. Other lines apply to all. A
  watch no line matches is flagged and blocks Confirm until fixed, e.g.
  `4 1.180.000 G`.
- **Strap and colors** can be typed in tag order, `{strap} {strap color} bd
  {case color}` (names or codes: `ss silver bd silver`, `LS BLK BD RSG`).
  Typed values override what Claude reads from the photo, so a full
  caption works even if the photo can't be read. Quantity: `1pcs`,
  `2 pcs`, `qty 2`, `x2`.
- **Barcode:** the bot reads barcodes **and QR labels** on the tags or box
  (e.g. AC's QR with `ACF9205BFRRGPN2` printed under it; a QR holding a
  web link, like a warranty card's, is ignored). If it can't decode a
  linear barcode, it takes the digits printed under the bars only when the
  check digit is right (shown with ❓). Nothing found → blank. Type it to
  set or fix it: `barcode 4901234567894` in the caption or as a reply (`bc`,
  `ean` work too). It's written to the sheet's `barcode` column at End intake.
  - **`(rec barcode)` in the caption** (also `rec bc`, `rekam barcode`)
    means "the photo shows the labels: record them". The bot then also scans
    zoomed-in parts of the photo (about 1 s), so small labels are found, and
    for **several watches in one photo** it matches each code to the **watch
    it sits on** (using where Claude saw each watch; a row of watches or a
    stack, top to bottom, both work), each marked ❓ to glance at. If it has
    no positions it uses reading order: a row left to right, a stack top to
    bottom, a grid row by row. Watches are numbered the same way.
    Example: `AC 9205BF semua warna 1.750.000 L (rec barcode)`. If it finds
    a different number of codes than watches, or none, it says so and
    doesn't guess: set them by number, `3 barcode <code>`.
- **List brands** (AC, EXP, CA, Seiko, Alba, Casio, Guess, Aigner): type
  the distributor's **list price**.
- **Nett brands** (Bonia, Timberland, Sezen, …): type the **cost**.
- **SALE brands** (Police, Festina, …): type the **selling price**.

The bot replies with what it read. ❓ marks anything it wasn't sure of.
Reply to that message to fix anything ("rubber not leather, ladies"), then
press ✅ Confirm. ✅ only appears once nothing required is missing.

## Sales and gross profit

From the menu pick **🧾 2. Sales** (or `/jual`). Then send one message per
sale, or a photo of the POS receipt. Outside sales mode, start the message
(or the receipt photo's caption) with `jual`.

```
jual SRPD53K1 1.850.000 qris
jual AC1007SS02C02G x2 900.000 cash
jual 4901234567894 1.200.000 shopee id
jual SRPD53K1 1.850.000
AC 1044 rose gold 1.180.000
qris 2.000.000 + cash 1.030.000
cust Budi 0812…
```

- **Product:** Kode Barang, barcode, brand + model (+ colours), or the
  product name as the receipt prints it. The bot finds it in accounting
  (read-only API) and shows the exact SKU, or buttons when several fit.
- **Price:** what the customer paid per piece. A whole-receipt discount is
  spread over the items. **Qty** `x2` / `2pcs`, else 1.
- **Channel** (default Outlet Toko): `ctwa`, `ctwa my`, `shopee id` / `my` /
  `sg` / `ph`. `reseller` = Wholesale. **Payment** (default cash): `cash`
  `bca` `mandiri` `bri` `cc` `debit` `qris` `midtrans`, split with `+`.
  Another day: `tgl 28`. Names match the accounting seeders (`config/sales.yaml`).
- **✅ Save writes at once** to the tab `Sales YYYY-MM` of the sale's month
  (one row per item) and refreshes the **Profit** tab (per month and per
  day: pieces, revenue, cost, gross profit, margin). A receipt number
  already in the sheet asks before saving again. `revoke S2026…` removes a
  sale.
- Reply to the card to fix: `1 900.000`, `1 x2`, `1 SRPD53K1`,
  `1 cost 450.000`, `hapus 2`, `tambah …`, `qris`, `shopee id`, `tgl 28`.

**Gross profit** = qty × (price − unit cost), as accounting computes it
(MDR fees not deducted). Unit cost, best first: accounting's average cost
(once its API returns it), the HBB on the bot's latest intake row, or an
estimate from the tag cipher in the product name (`… - DTMO` → HJB → HBB by
the brand's discounts / markup, ±Rp1,000). A typed cost wins. No cost →
the row is kept but left out of profit, never guessed.

`laba` (today), `laba kemarin`, `laba 28`, `laba bulan ini`, `laba nov`,
`laba 2026-11` (or `/laba …`) reply with pieces, revenue, cost, gross
profit, margin and GP per piece.

## Changing the spreadsheet

`/sheet` shows the spreadsheet in use (name, ID, link to this month's tab)
and the bot's Google service-account email. An admin (`ADMIN_USER_IDS` in
`.env`) switches with `/sheet set <ID or full link>`:

1. Share the new spreadsheet with that service-account email as **Editor**.
2. `/sheet set https://docs.google.com/spreadsheets/d/…/edit`. The bot
   checks it can open the file, shows its title and asks to confirm.
3. On ✅ Switch it creates the month tab and Legend there, uses it at once
   and updates `SHEET_ID` in `.env` (kept after restarts).

**A clean slate** (both admin-only, ask first, and are refused while anyone
has staged items, so one session's receipts aren't split):

- `/sheet fresh [label]` — empty month tab **now**, same file. The current
  month tab is renamed (to your label, or `Intake 2026-11 (old 26-11 15:40)`)
  and kept as is; a new empty `Intake 2026-11` takes its place. The renamed
  tab is out of the bot's same-day and duplicate checks, so import any
  rows still in it from that tab. A new month needs nothing: on the 1st the
  bot starts the new month tab by itself.
- `/sheet new [name]` — a brand-new spreadsheet file, then switches to it
  like `/sheet set`. Google service accounts have no storage of their own,
  so this needs `SHEET_FOLDER_ID` in `.env`: a folder in a **Shared Drive**
  with the service account as Content manager. Without it the bot explains
  the manual route (create a file, share it, `/sheet set <link>`).

Rows already in the old spreadsheet stay there.

## Install on the server

Needs Python 3.11+ and an always-on Linux machine with outbound internet.
No domain or open ports are needed: the bot connects out to Telegram
(long-polling).

```bash
sudo useradd --system --create-home --home-dir /opt/product-intake-bot intakebot
sudo -u intakebot git clone https://github.com/zerocool910/product-intake-bot /opt/product-intake-bot
cd /opt/product-intake-bot
sudo -u intakebot python3 -m venv .venv
sudo -u intakebot .venv/bin/pip install -r requirements.txt
sudo -u intakebot cp .env.example .env   # then edit .env
```

What `.env` needs:

1. **Telegram:** create a bot with @BotFather and put the token in
   `TELEGRAM_BOT_TOKEN`.
2. **Claude:** an API key from console.anthropic.com goes in `ANTHROPIC_API_KEY`.
3. **Google Sheets:** in Google Cloud, create a service account, enable the
   Google Sheets API, and download its JSON key to the path in
   `GOOGLE_SERVICE_ACCOUNT_FILE`. Create a spreadsheet, **share it with the
   service account's email as Editor**, and put its ID in `SHEET_ID`. The
   bot creates the `Intake` tab and header row itself.
4. **Allowlist:** start the bot, message it, and it replies with your
   Telegram ID. Add it (and each staff member's) to `ALLOWED_USER_IDS`,
   then restart.

Run once in the foreground to check:

```bash
sudo -u intakebot .venv/bin/python -m intake_bot
```

Then install it as a service (starts on boot, restarts if it crashes):

```bash
sudo /opt/product-intake-bot/scripts/intakebotctl install
```

After that, `intakebotctl` is a normal command:

| Command | What it does |
|---|---|
| `intakebotctl status` | Running or not, since when, last few log lines |
| `intakebotctl start` / `stop` / `restart` | Start, stop, restart the bot |
| `intakebotctl logs` | Last 100 log lines (`intakebotctl logs 500` for more) |
| `intakebotctl follow` | Live log, Ctrl+C to quit |
| `intakebotctl errors` | Only warnings and errors from the last 24 h |
| `intakebotctl update` | `git pull`, install requirements, run tests, restart; won't restart if tests fail |
| `intakebotctl uninstall` | Remove the service (keeps code, `.env`, `data/`, logs) |

Logs go to the system journal and, with `LOG_FILE` set in `.env` (the
default), also to `/var/log/product-intake-bot/bot.log`, rotated at
midnight with `LOG_KEEP_DAYS` (30) days kept. The bot token is masked in
all logs. Set `LOG_LEVEL=DEBUG` in `.env` and restart for more detail.

**Back up `data/`.** It holds the item photos and the SQLite file of
pending/confirmed items.

## Importing into accounting

Open the sheet → this month's tab (e.g. `Intake 2026-11`) → File → Download → Microsoft Excel →
upload at `/products-import`. The importer only reads the **active** tab,
so have the month tab (e.g. `Intake 2026-11`) selected when you download. The audit columns after the
import columns (`intake_id` … `notes`) are for people, and the importer
ignores them.

## Changing codes, brands or rates

Edit `config/codes.yaml` / `config/brands.yaml`, then restart. Names there
must match the accounting app's Brand / Strap Type / Color / Index Type
names exactly, because that's what the importer matches on. To check after
either side changes:

```bash
python scripts/check_accounting_seeders.py /path/to/globaltimecollection-accounting
```

A brand's `code` is what prints as `{Brand}` on the tag, unless
`print_code_on_tag: false` (Seiko, Casio) or there's no code, in
which case the full name prints. This is the same rule as the accounting
app. If the owner changes a brand on the accounting `/brands` screen, make
the same change in `config/brands.yaml`, because the checker only reads
the seeders.

## Development

```bash
pip install -r requirements.txt
python -m pytest
```

Layout:

| Path | What |
|---|---|
| `intake_bot/catalog.py` | Loads `config/*.yaml` |
| `intake_bot/pricing.py` | HBB/HJB from the typed number, by brand scheme |
| `intake_bot/naming.py` | Price cipher, printed name, AC/EXP/CA SKU |
| `intake_bot/item.py` | Item fields, required-column checks, import row |
| `intake_bot/caption.py` | Caption parsing (price, brand, gender, ref, qty) |
| `intake_bot/vision.py` | Claude calls: read photo, apply correction |
| `intake_bot/store.py` | SQLite for pending items |
| `intake_bot/sheet.py` | Google Sheets append and duplicate-name check |
| `intake_bot/bot.py` | Telegram handlers |
| `intake_bot/sales.py` | Sales: parsing, product matching, cost, gross profit |
| `intake_bot/sales_bot.py` | Sales: Telegram flow (mixed into the bot) |
| `intake_bot/sales_sheet.py` | Sales YYYY-MM tabs and the Profit tab |
| `intake_bot/barcode.py` | Barcode decoding and typed barcodes |
