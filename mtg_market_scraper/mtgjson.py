"""MTGJSON's files: Cardmarket's daily trend prices, the cards they belong to and the sets.

MTGJSON reads Cardmarket's price guide once a day and publishes its trend and trend-foil per card,
keyed by MTGJSON's card uuid and dated with the day of its build: AllPricesToday holds that day,
AllPrices the last 90 days. Each price is under paper -> cardmarket -> retail -> finish -> {day: value},
finish being "normal" (trend), "foil" or "etched" (trend-foil). The identifiers CSV files map each uuid to
Cardmarket's idProduct (mcmId) and idMetacard (mcmMetaId); the cards and tokens CSV files give its name
and set, and the sets CSV file the set's Cardmarket expansion (mcmId). Cardmarket's low and averages are
not published by MTGJSON.
"""

import csv
import gzip
import logging
import lzma
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import ijson

from .config import MTGJSON_CARD_URLS, MTGJSON_IDENTIFIER_URLS, MTGJSON_SETS_URL
from .expansions import read_sets
from .store import CardRow, PriceRow

logger = logging.getLogger(__name__)

FETCH_ATTEMPTS = 3
HEADERS = {'User-Agent': 'MTGMarketScraper/0.2'}
TRANSPORT = None  # replaced in tests

# Where a product has both, a foil price wins over an etched one for trend_foil.
FINISHES = {'normal': (False, 0), 'foil': (True, 0), 'etched': (True, 1)}

# The cards CSV carries long text columns (rules text, flavor).
csv.field_size_limit(1 << 24)


def download(url, path):
    """Stream a (large) file to disk; transport errors and 5xx are retried with backoff, 4xx raise at once."""
    for attempt in range(FETCH_ATTEMPTS):
        try:
            with httpx.Client(transport=TRANSPORT, timeout=600, follow_redirects=True, headers=HEADERS) as client:
                with client.stream('GET', url) as response:
                    response.raise_for_status()
                    with open(path, 'wb') as out:
                        for chunk in response.iter_bytes(1 << 20):
                            out.write(chunk)
            return
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code >= 500
            if not retryable or attempt == FETCH_ATTEMPTS - 1:
                raise
            logger.warning('Downloading %s failed (%s), retrying', url, exc)
            time.sleep(5 * 2**attempt)


def file_name(url):
    return url.rsplit('/', 1)[-1]


def read_csv(path):
    with gzip.open(path, 'rt', newline='', encoding='utf-8') as f:
        yield from csv.DictReader(f)


def read_identifiers(paths):
    """Map MTGJSON uuid -> (Cardmarket idProduct, idMetacard or None), for the uuids that have an mcmId."""
    ids = {}
    for path in paths:
        for row in read_csv(path):
            if row.get('mcmId'):
                ids[row['uuid']] = (int(row['mcmId']), int(row['mcmMetaId']) if row.get('mcmMetaId') else None)
    return ids


def read_cards(paths, identifiers, sets):
    """One CardRow per Cardmarket product, from MTGJSON's cards and tokens CSV files.

    A product can have several uuids (the faces of a card): the front face (side "a", or no side) names it.
    The expansion is the Cardmarket expansion of the card's set; MTGJSON does not say which cards of a set
    Cardmarket files under its ": Extras", so those get the main one."""
    expansions = {s['code']: int(s['mcmId']) for s in sets if s.get('code') and s.get('mcmId')}
    best = {}
    for path in paths:
        for row in read_csv(path):
            ids = identifiers.get(row['uuid'])
            if ids is None:
                continue
            id_product, id_metacard = ids
            rank = 0 if (row.get('side') or 'a') == 'a' else 1
            if id_product in best and best[id_product][0] <= rank:
                continue
            best[id_product] = (rank, CardRow(
                id_product=id_product, name=row['name'], id_expansion=expansions.get(row.get('setCode')),
                id_metacard=id_metacard))
    return [card for _, card in sorted(best.values(), key=lambda item: item[1].id_product)]


@dataclass
class Catalogue:
    """The cards MTGJSON links to Cardmarket, and its sets."""

    cards: list[CardRow]
    mcm: dict[str, int]  # uuid -> idProduct
    sets: list[dict]


def download_catalogue(fetch, workdir):
    """Download MTGJSON's identifiers, cards, tokens and sets into workdir and read them."""
    paths = {}
    for url in (*MTGJSON_IDENTIFIER_URLS, *MTGJSON_CARD_URLS, MTGJSON_SETS_URL):
        path = Path(workdir) / file_name(url)
        logger.info('Downloading %s', url)
        fetch(url, path)
        paths[url] = path
    identifiers = read_identifiers([paths[url] for url in MTGJSON_IDENTIFIER_URLS])
    sets = read_sets(paths[MTGJSON_SETS_URL].read_bytes())
    cards = read_cards([paths[url] for url in MTGJSON_CARD_URLS], identifiers, sets)
    return Catalogue(cards=cards, mcm={uuid: ids[0] for uuid, ids in identifiers.items()}, sets=sets)


def prices_date(prices_path):
    """The day an AllPrices(Today) file was built, from its meta."""
    with lzma.open(prices_path, 'rb') as f:
        return date.fromisoformat(next(ijson.items(f, 'meta')).get('date'))


def price_rows(prices_path, mcm, wanted_products, wanted_day):
    """Yield (id_product, day, foil, rank, value) from an xz-compressed AllPrices(Today) file, streamed.

    Only products in wanted_products and days for which wanted_day(day) is true are kept."""
    with lzma.open(prices_path, 'rb') as f:
        for uuid, providers in ijson.kvitems(f, 'data', use_float=True):
            id_product = mcm.get(uuid)
            if id_product not in wanted_products:
                continue
            retail = ((providers.get('paper') or {}).get('cardmarket') or {}).get('retail') or {}
            for finish, series in retail.items():
                if finish not in FINISHES:
                    continue
                foil, rank = FINISHES[finish]
                for day, value in series.items():
                    if value is not None and wanted_day(day):
                        yield id_product, day, foil, rank, value


def day_prices(rows):
    """One PriceRow per product from the rows of a single day: trend from "normal", trend_foil from "foil"
    or else "etched"; where several uuids of a product disagree, the lowest price."""
    best = {}
    for id_product, _day, foil, rank, value in rows:
        key = (id_product, foil)
        if key not in best or (rank, value) < best[key]:
            best[key] = (rank, value)
    prices = {}
    for (id_product, foil), (_rank, value) in best.items():
        row = prices.setdefault(id_product, PriceRow(id_product))
        setattr(row, 'trend_foil' if foil else 'trend', Decimal(f'{value:.2f}'))
    return [prices[p] for p in sorted(prices)]
