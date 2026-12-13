"""MTGJSON URLs, rising thresholds and runtime settings."""

import os
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

# MTGJSON dates its prices with the (UTC) day of its build: a file's day and "today" are taken in UTC.
PRICES_TZ = timezone.utc

# MTGJSON's Cardmarket prices: today's (daily sync) and the last 90 days (backfill).
MTGJSON_PRICES_TODAY_URL = 'https://mtgjson.com/api/v5/AllPricesToday.json.xz'
MTGJSON_PRICES_URL = 'https://mtgjson.com/api/v5/AllPrices.json.xz'
# uuid -> Cardmarket idProduct (mcmId) and idMetacard (mcmMetaId).
MTGJSON_IDENTIFIER_URLS = (
    'https://mtgjson.com/api/v5/csv/cardIdentifiers.csv.gz',
    'https://mtgjson.com/api/v5/csv/tokenIdentifiers.csv.gz',
)
# uuid -> name and set code.
MTGJSON_CARD_URLS = (
    'https://mtgjson.com/api/v5/csv/cards.csv.gz',
    'https://mtgjson.com/api/v5/csv/tokens.csv.gz',
)
# MTGJSON's sets carry Cardmarket's expansion id and name (mcmId, mcmName, and mcmIdExtras for "<set>: Extras").
MTGJSON_SETS_URL = 'https://mtgjson.com/api/v5/csv/sets.csv.gz'


# Rising measures: a card is measured when priced >= MEASURE_MIN_PRICE and its window starts at
# >= MIN_START_PRICE (a new card's first prices of a few cents are not a rise); the other values are the
# default thresholds the Rising dashboard applies.
RISING = {
    'MEASURE_MIN_PRICE': '1.00',
    'MIN_START_PRICE': '1.00',
    'MIN_PRICE': '5.00',
    'WINDOWS': [14, 28, 56],
    'MIN_GAIN': 0.15,
    'MIN_R2': 0.0,
    'MIN_COVERAGE': 0.8,
    'BUCKETS': 4,
    'MIN_RISING_STEPS': 2,
    'MAX_JUMP_SHARE': 0.5,
}

# A sync tries at most ATTEMPTS times, RETRY_SECONDS apart.
ATTEMPTS = 4
RETRY_SECONDS = 900


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path


def load_settings():
    return Settings(database_url=os.environ['DATABASE_URL'], data_dir=Path(os.environ.get('DATA_DIR', 'data')))
