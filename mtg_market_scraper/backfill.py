"""Backfill: the last ~90 days of trend prices from MTGJSON's AllPrices, for the days with no prices yet.

MTGJSON keeps the last 90 days of Cardmarket's trend and trend-foil (see mtgjson.py); the daily sync only
reads the day's own file. Only trend and trend_foil are filled.
"""

import logging
import tempfile
from pathlib import Path

from sqlalchemy import func, select, text

from .config import MTGJSON_PRICES_URL
from .models import Price
from .mtgjson import download, download_catalogue, price_rows
from .rising import compute_rising
from .store import upsert_cards
from .sync import refresh_names

logger = logging.getLogger(__name__)


def store_history(session, rows):
    """Insert one price row per product and day, with trend and trend_foil; returns the rows inserted."""
    session.execute(text(
        'CREATE TEMP TABLE history_in (id_product int, day date, foil bool, rank int, value numeric(10, 2)) '
        'ON COMMIT DROP'))
    driver = session.connection().connection.driver_connection
    with driver.cursor() as cursor, cursor.copy('COPY history_in FROM STDIN') as copy:
        for id_product, day, foil, rank, value in rows:
            copy.write_row((id_product, day, foil, rank, f'{value:.2f}'))
    inserted = session.scalar(text("""
        WITH inserted AS (
            INSERT INTO price (id_product, day, trend, trend_foil)
            SELECT id_product, day,
                   (array_agg(value ORDER BY rank, value) FILTER (WHERE NOT foil))[1],
                   (array_agg(value ORDER BY rank, value) FILTER (WHERE foil))[1]
            FROM history_in
            GROUP BY id_product, day
            ON CONFLICT DO NOTHING
            RETURNING 1
        )
        SELECT count(*) FROM inserted
    """))
    session.commit()
    session.execute(text('ANALYZE price'))
    session.commit()
    return inserted


def backfill(session, today, fetch=download):
    """Fill the days before today that have no prices yet, then recompute rising. Returns the rows inserted.

    The cards MTGJSON links to Cardmarket are added first, so it also works on an empty database. Today is
    left to the daily sync."""
    stored = {str(d) for d in session.scalars(select(Price.day).distinct())}
    with tempfile.TemporaryDirectory() as workdir:
        catalogue = download_catalogue(fetch, workdir)
        upsert_cards(session, catalogue.cards, update=False)
        session.commit()
        prices = Path(workdir) / 'AllPrices.json.xz'
        logger.info('Downloading %s', MTGJSON_PRICES_URL)
        fetch(MTGJSON_PRICES_URL, prices)
        products = {c.id_product for c in catalogue.cards}
        rows = price_rows(prices, catalogue.mcm, products, lambda day: day < str(today) and day not in stored)
        inserted = store_history(session, rows)
    latest = session.scalar(select(func.max(Price.day)))
    if inserted and latest is not None:
        compute_rising(session, latest)
    refresh_names(session, catalogue.sets)
    return inserted
