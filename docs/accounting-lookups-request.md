# Request for accounting: expose the lookup tables so the intake bot's config follows the DB

Paste this to the accounting session. Nothing here changes how accounting
works today; it only makes the tables readable and documented.

## Why

`/products-import` matches **strap types, colours, index types** (and brands)
by **name** against the DB tables the owner edits in the admin UI. The intake
bot (repo `zerocool910/product-intake-bot`) keeps a mirror in
`config/codes.yaml` and checks it with a script that parses accounting's
*seeders*. That misses everything added later in the admin UI, so the mirror
drifts. The owner has just asked for the bot to be able to add a colour or
material itself (`/addcolor`, `/addstrap`); those are stop-gaps flagged "must
also exist in accounting with the same name".

**Rule we want:** accounting's **database stays the runtime source of truth**.
The yaml files (bot) and the docs (accounting) are *generated from / updated to
match* it, never the other way round, and never read by accounting at runtime.

## What to build (accounting side)

1. **Read-only endpoint** next to the existing intake API, same token auth:

   `GET /api/intake/lookups` →
   ```json
   {
     "strap_types": [{"name": "Leather", "code": "LS"}],
     "colors":      [{"name": "White", "code": "WHT", "number": "01"}],
     "index_types": [{"name": "Numeral", "code": "NUM"}],
     "genders":     [{"name": "Gents", "code": "G"}]
   }
   ```
   Same field names the bot's `config/codes.yaml` uses (`name`, `code`,
   `number` for colours only), ordered as in the DB. Include brands only if
   cheap; the bot's brand file carries pricing rules that aren't lookup data.

2. **Artisan command** `php artisan lookups:export` that writes the same
   content as YAML to `docs/lookup-tables.yaml` (format identical to the bot's
   `codes.yaml` sections). Run it after changing a table in the admin UI (or
   hook it to the model `saved`/`deleted` events in local/dev) and commit the
   result, so the repo's documentation always matches the DB.

3. **Docs:** in `docs/product-import-template.md` state that the lookup
   tables live in the DB, list `GET /api/intake/lookups` and
   `docs/lookup-tables.yaml`, and say that new colours / materials are added
   in the admin UI (not in seeders only). Keep seeders as the initial data.

4. **Checks:** a feature test that the endpoint's output equals the tables,
   and one that `lookups:export` is idempotent.

## What the bot will do once that exists (not built yet, parked as open issue 6)

- `scripts/sync_codes.py` fetches `/api/intake/lookups` and rewrites
  `config/codes.yaml`; the seeder check script then compares against the
  endpoint instead of the PHP seeders.
- Bot-added rows (`/addcolor`, `/addstrap`) disappear from the "added" list as
  soon as the same name is in `config/codes.yaml`.

## Please confirm / answer

- Endpoint path and auth (reuse the intake token?).
- Is the colour `number` stable and unique in the DB, and who assigns it? The
  bot only uses it to preview the AC/EXP/CA generated SKU.
- Any lookup tables besides strap types, colours, index types and genders that
  the importer matches by name?
