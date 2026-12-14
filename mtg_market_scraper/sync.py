"""One daily sync: MTGJSON's Cardmarket prices of the day into the database, with retries and a file archive."""

import gzip
import json
import logging
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import func, select, text

from .config import ATTEMPTS, MTGJSON_PRICES_TODAY_URL, RETRY_SECONDS
from .expansions import refresh_expansions
from .models import Price
from .mtgjson import Catalogue, day_prices, download, download_catalogue, prices_date, price_rows
from .rising import compute_rising
from .store import CardRow, delete_prices, imported, insert_prices, log_run, upsert_cards

logger = logging.getLogger(__name__)

PRICES_FILE = 'AllPricesToday.json.xz'


class GuideNotReady(Exception):
    """MTGJSON has not published today's prices yet."""


@dataclass
class ImportResult:
    day: date
    cards: int
    prices: int


def day_dir(data_dir, day):
    return Path(data_dir) / f'{day:%Y-%m-%d}'


def archive_path(data_dir, day, kind):
    return day_dir(data_dir, day) / f'{kind}.json.gz'


def archive(data_dir, day, kind, payload):
    path = archive_path(data_dir, day, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(payload).encode()))
    return path


def read_archive(data_dir, day, kind):
    return json.loads(gzip.decompress(archive_path(data_dir, day, kind).read_bytes()))


def archive_day(data_dir, day, prices_path, catalogue):
    """Keep the day's prices file as downloaded, and the catalogue it was read with (the cards CSV files are
    too large to keep every day)."""
    day_dir(data_dir, day).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(prices_path, day_dir(data_dir, day) / PRICES_FILE)
    archive(data_dir, day, 'cards', {'mcm': catalogue.mcm, 'cards': [asdict(c) for c in catalogue.cards]})
    archive(data_dir, day, 'mtgjson_sets', catalogue.sets)


def read_archived_catalogue(data_dir, day):
    cards = read_archive(data_dir, day, 'cards')
    sets_path = archive_path(data_dir, day, 'mtgjson_sets')
    sets = read_archive(data_dir, day, 'mtgjson_sets') if sets_path.exists() else None
    return Catalogue(cards=[CardRow(**c) for c in cards['cards']], mcm=cards['mcm'], sets=sets)


def refresh_names(session, sets):
    """Best effort: a failure is logged, leaves the names as they were and never fails the import."""
    try:
        refresh_expansions(session, sets)
    except Exception:
        session.rollback()
        logger.exception('Refreshing expansion names failed')


def store(session, day, prices_path, catalogue, replace=False):
    """Write one day's new cards and its prices in a single transaction; replace drops that day's prices
    first. Rising and expansion names only follow a day at least as recent as the stored prices.

    Cards already stored keep their name and expansion: those imported from Cardmarket carry its own
    names (e.g. "(V.1)" variants), which MTGJSON does not."""
    latest = session.scalar(select(func.max(Price.day)))
    is_latest = latest is None or day >= latest
    products = {c.id_product for c in catalogue.cards}
    prices = day_prices(price_rows(prices_path, catalogue.mcm, products, lambda d: d == str(day)))
    upsert_cards(session, catalogue.cards, update=False)
    if replace:
        delete_prices(session, day)
    inserted = insert_prices(session, day, prices)
    session.commit()
    # Fresh statistics: without them the rising query that follows can pick a plan that never ends.
    session.execute(text('ANALYZE price'))
    session.commit()
    if is_latest:
        compute_rising(session, day)
        if catalogue.sets is not None:
            refresh_names(session, catalogue.sets)
    return ImportResult(day=day, cards=len(catalogue.cards), prices=inserted)


def import_day(session, today, data_dir, fetch=download):
    """Import the published prices: today's, or an earlier day's never imported (MTGJSON published it
    too late for that day's sync, and the next build would overwrite it)."""
    with tempfile.TemporaryDirectory() as workdir:
        prices_path = Path(workdir) / PRICES_FILE
        fetch(MTGJSON_PRICES_TODAY_URL, prices_path)
        day = prices_date(prices_path)
        if day > today or (day < today and imported(session, day)):
            raise GuideNotReady(f'MTGJSON prices are dated {day}, expected {today}')
        catalogue = download_catalogue(fetch, workdir)
        archive_day(data_dir, day, prices_path, catalogue)
        return store(session, day, prices_path, catalogue)


def sync(session, today, data_dir, fetch=download, sleep=time.sleep):
    """Import today's prices unless already fully imported. True when today is done."""
    done = imported(session, today)
    session.commit()
    if done:
        return True
    for attempt in range(1, ATTEMPTS + 1):
        started = datetime.now(timezone.utc)
        try:
            result = import_day(session, today, data_dir, fetch)
        except Exception as exc:
            session.rollback()
            logger.warning('Attempt %d/%d failed: %s', attempt, ATTEMPTS, exc)
            log_run(session, attempt, started, 'failed', error=f'{type(exc).__name__}: {exc}')
        else:
            logger.info('%d cards, %d prices for %s', result.cards, result.prices, result.day)
            log_run(session, attempt, started, 'ok', guide_date=result.day, cards=result.cards, prices=result.prices)
            if result.day == today:
                return True
            logger.warning('Attempt %d/%d imported the late prices of %s; still waiting for %s',
                           attempt, ATTEMPTS, result.day, today)
        if attempt < ATTEMPTS:
            sleep(RETRY_SECONDS)
    logger.error('Giving up on %s', today)
    return False


def reimport(session, day, data_dir):
    """Import an archived day again, replacing that day's prices, without downloading anything.

    Only days imported from MTGJSON can be: days imported from Cardmarket's own guides are not."""
    prices_path = day_dir(data_dir, day) / PRICES_FILE
    if not prices_path.exists() or not archive_path(data_dir, day, 'cards').exists():
        raise FileNotFoundError(f'No MTGJSON prices archived for {day} under {day_dir(data_dir, day)}')
    return store(session, day, prices_path, read_archived_catalogue(data_dir, day), replace=True)
