# MTG Market Scraper

Tracks the Cardmarket trend price of **Magic: The Gathering** cards over time and shows it in
Grafana. Magic is the only game: there is no game column or selector anywhere.

All the data comes from [MTGJSON](https://mtgjson.com), which reads Cardmarket's price guide once a day
and republishes its trend (normal and foil) for every card it links to Cardmarket. Cardmarket itself is
not contacted.

- **Daily sync** (`python -m mtg_market_scraper sync`): downloads MTGJSON's prices of the day
  (`AllPricesToday`) and its cards into a PostgreSQL + TimescaleDB hypertable, one row per card per day.
- **Backfill** (`python -m mtg_market_scraper backfill`, once): the last ~90 days from MTGJSON's
  `AllPrices`.
- **Rising cards**: after the import, every card priced ≥ 1 € is measured over 14, 28 and 56 days
  (gain, steadiness R², days with a price, rising quarters, largest single-day jump). A window must
  also start at ≥ 1 €: a new card's first prices of a few cents are not a rise. The Rising
  dashboard applies the thresholds (defaults: ≥ 5 €, +15 %, no single-day spikes).
- **Expansion names** come from MTGJSON's sets, which carry Cardmarket's own name and id for most
  real sets and their ": Extras". Names stored while Cardmarket was the source (derived from its
  sealed products, for promos, Secret Lair, …) are kept. Wrong or missing names can be fixed by hand in
  [`mtg_market_scraper/expansion_overrides.json`](mtg_market_scraper/expansion_overrides.json) (`{"6381": "Name"}`);
  an expansion with no name shows its id, e.g. `#5229`.
- **Grafana** with three dashboards, provisioned from [`grafana/`](grafana/): **Rising** (pick the
  window, normal/foil, thresholds), **Card detail** (search a card, its image from
  [Scryfall](https://scryfall.com), its trend and foil trend over time) and **Imports** (whether
  today's prices are in,
  every sync attempt with its error, cards priced per day, days with no prices and how to fill
  them). Login only.

## Running locally

```sh
cp .env.example .env          # set the passwords
docker compose up -d --build  # db, Grafana on http://localhost:3000, and one sync
docker compose run --rm sync python -m mtg_market_scraper backfill  # once: ~90 days of history
docker compose run --rm sync  # sync again
```

Grafana reads the database as `grafana_reader`, a role that can only read. The sync's migrations create
it with `MTG_MARKET_SCRAPER_DB_READER_PASSWORD` when it is missing — also on a database volume that already
exists — and let it read every table. Changing that password later is done by hand
(`ALTER ROLE grafana_reader PASSWORD '...'`). `GRAFANA_ADMIN_PASSWORD` only applies when the Grafana
volume is first created.

## What MTGJSON has, and what it does not

- Cards are keyed by Cardmarket's `idProduct`, which MTGJSON gives as `mcmId` (its identifiers CSV
  files); the name and set come from its cards and tokens CSV files, the expansion from its sets
  (`mcmId`). MTGJSON does not say which cards of a set Cardmarket files under its ": Extras", so new
  cards get the main expansion.
- MTGJSON's Cardmarket price of a day is that day's price guide trend: `normal` → `trend`, `foil` and
  `etched` → `trend_foil` (foil first; where several MTGJSON cards share a product, the lowest).
  Checked on 2026-11-01 against Cardmarket's own guide: the same value for 100 % of normal and 99.9 %
  of foil prices.
- **Not published by MTGJSON:** Cardmarket's low and 1/7/30-day averages (those columns only hold the
  days imported from Cardmarket itself, and the dashboards no longer show them), and the singles
  MTGJSON does not link to Cardmarket — about 30 % of those priced ≥ 1 €: third-party tokens, alters,
  foreign-only and unofficial printings. Their history stops at the last day imported from Cardmarket;
  on Card detail their trend carries the date of that day.
- Cards already stored keep their name and expansion: those imported from Cardmarket keep its own
  names (e.g. "(V.1)" variants).
- MTGJSON dates its prices with the (UTC) day of its build; the sync takes "today" in UTC too.

## Backfill

`python -m mtg_market_scraper backfill` loads the last ~90 days MTGJSON keeps. Run it **once** (it also
adds the cards, so it works on an empty database). It downloads `AllPrices.json.xz` (~50 MB, 1.2 GB once
decompressed, read as a stream) and the identifiers, cards and sets files, and takes a few minutes.

- Only days with no prices at all, before today, are filled: days already imported are never touched,
  and today is left to the daily sync. Rerunning it fills just the gaps (a day the sync missed, within
  MTGJSON's 90 days). Rising is recomputed at the end.

## Database

The tables are SQLAlchemy models in [`mtg_market_scraper/models.py`](mtg_market_scraper/models.py); the schema is managed with
Alembic migrations in [`mtg_market_scraper/migrations`](mtg_market_scraper/migrations), which the sync applies on every run. After
changing a model, generate a migration and review it (TimescaleDB specifics, such as the `price`
hypertable, are written by hand in the migrations):

```sh
DATABASE_URL=postgresql://mtg_market_scraper:mtg_market_scraper@localhost:5432/mtg_market_scraper uv run alembic revision --autogenerate -m "Describe the change"
```

A test fails when the models and the migrations disagree.

Tests need a TimescaleDB database; each test works in its own throwaway schema, migrated with Alembic:

```sh
docker compose up -d db
uv run pytest               # TEST_DATABASE_URL defaults to the compose database
```

## Daily sync

`python -m mtg_market_scraper sync` is a one-shot command meant to run **once a day** from an external
scheduler, after MTGJSON publishes the day's prices. MTGJSON gives no fixed time; on 2026-12-13 its
`AllPricesToday.json.xz` was published at 06:14 UTC (07:14 Rome), so run the sync at about **08:00
Europe/Rome** and check for a few days, on the Imports dashboard, that the first attempt succeeds.

- A failed import — network error, or prices still dated yesterday — is retried up to **4 attempts,
  15 minutes apart** (about 45 minutes at most).
- Prices still dated an earlier day that was never imported (MTGJSON published them too late for that
  day's sync) are imported under their own day before waiting for today's, so they are not lost when the
  next build overwrites them. Rising and expansion names only follow them when it is the most recent day
  stored.
- Run it again later in the day (e.g. at 12:30 and 20:30) to catch prices published late: a day
  already imported exits at once.
- The command exits non-zero if the import still failed, so the scheduler can report it.
- Idempotent: a day fully imported (prices, rising, names) is skipped, so a manual rerun only
  does what is missing.
- Every attempt is logged in the `import_run` table (shown on the Imports dashboard, and on Rising as "Last import").
- The day's prices file (`AllPricesToday.json.xz`, as downloaded), the cards it was read with and the
  sets are kept under `DATA_DIR/<date>/`. To import an archived day again, replacing that day's prices
  (e.g. after fixing an import bug): `python -m mtg_market_scraper reimport --date 2026-11-01`. Days
  archived while Cardmarket was the source (`price_guide.json.gz`, …) cannot be reimported any more.

## Production

- A new, empty PostgreSQL database with the TimescaleDB extension. The sync applies the Alembic
  migrations on every run.
- The migrations also create the read-only `grafana_reader` role, with `MTG_MARKET_SCRAPER_DB_READER_PASSWORD`.
  Only if the sync's database user may not create roles (a managed database, or a deliberately
  restricted user), create it once by hand — `CREATE ROLE grafana_reader LOGIN PASSWORD '...';` — and
  the migrations just grant it read access.
- Run the image (`ghcr.io/<owner>/mtg-market-scraper`, default command `python -m mtg_market_scraper sync`) once a day with
  `DATABASE_URL` (and `MTG_MARKET_SCRAPER_DB_READER_PASSWORD`, see above) set and a persistent volume on `/app/data`.
  Run the same image once with `python -m mtg_market_scraper backfill`.
- Run Grafana with the files in `grafana/provisioning` mounted on `/etc/grafana/provisioning`, the
  dashboards in `grafana/dashboards` on `/var/lib/grafana/dashboards`, and the variables below.
  Disable anonymous access and sign-up as `docker-compose.yml` does; HTTPS is terminated by the reverse
  proxy in front of it.

## Configuration

| Variable | Used by | Meaning |
|---|---|---|
| `DATABASE_URL` | sync | PostgreSQL URL; the database needs the TimescaleDB extension |
| `DATA_DIR` | sync | where downloaded files are archived (`/app/data` in the image) |
| `POSTGRES_PASSWORD` | compose | password of the `mtg_market_scraper` database user |
| `MTG_MARKET_SCRAPER_DB_HOST`, `MTG_MARKET_SCRAPER_DB_NAME` | Grafana | database host and name for the datasource |
| `MTG_MARKET_SCRAPER_DB_SSLMODE` | Grafana | SSL mode of the datasource connection (default `disable`) |
| `MTG_MARKET_SCRAPER_DB_READER_PASSWORD` | sync, Grafana | password of the `grafana_reader` role; the sync creates the role with it when missing |
| `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` | compose | the Grafana login (`GF_SECURITY_ADMIN_*`) |
