"""A fake MTGJSON: its prices, identifiers, cards and sets files, built from small Python values."""

import csv
import gzip
import io
import json
import lzma

from mtg_market_scraper.config import (MTGJSON_CARD_URLS, MTGJSON_IDENTIFIER_URLS, MTGJSON_PRICES_TODAY_URL,
                                       MTGJSON_PRICES_URL, MTGJSON_SETS_URL)


def gz_csv(header, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return gzip.compress(out.getvalue().encode())


def identifiers_csv(rows):
    """rows: (uuid, mcmId[, mcmMetaId]), with MTGJSON's columns (only some)."""
    return gz_csv(['uuid', 'scryfallId', 'mcmId', 'mcmMetaId'],
                  [(r[0], 'x', r[1], r[2] if len(r) > 2 else '') for r in rows])


def cards_csv(rows):
    """rows: (uuid, name, setCode[, side])."""
    return gz_csv(['artist', 'name', 'setCode', 'side', 'text', 'uuid'],
                  [('Someone', r[1], r[2], r[3] if len(r) > 3 else '', 'Long, "quoted"\ntext', r[0]) for r in rows])


def sets_csv(rows):
    """rows: (code, mcmId, mcmName, mcmIdExtras)."""
    return gz_csv(['code', 'name', 'mcmId', 'mcmName', 'mcmIdExtras'], [(r[0], r[2], r[1], r[2], r[3]) for r in rows])


def prices_xz(day, cards):
    """cards: uuid -> {finish: {day: value}} -> xz-compressed AllPrices(Today).json bytes."""
    data = {uuid: {'paper': {
        'cardmarket': {'buylist': {}, 'retail': finishes, 'currency': 'EUR'},
        'tcgplayer': {'buylist': {}, 'retail': {'normal': {str(day): 999}}, 'currency': 'USD'},
    }} for uuid, finishes in cards.items()}
    return lzma.compress(json.dumps({'meta': {'date': str(day), 'version': '5.3.0'}, 'data': data}).encode())


class FakeMtgjson:
    """Serves MTGJSON's files; prices_today can be a list of (day, cards) served in order (the last one stays),
    and errors maps a url to an exception raised every time."""

    def __init__(self, identifiers=(), cards=(), tokens=(), sets=(), prices_today=None, all_prices=None):
        self.files = {
            MTGJSON_IDENTIFIER_URLS[0]: identifiers_csv(identifiers),
            MTGJSON_IDENTIFIER_URLS[1]: identifiers_csv([]),
            MTGJSON_CARD_URLS[0]: cards_csv(cards),
            MTGJSON_CARD_URLS[1]: cards_csv(tokens),
            MTGJSON_SETS_URL: sets_csv(sets),
        }
        if all_prices is not None:
            self.files[MTGJSON_PRICES_URL] = prices_xz('2026-11-03', all_prices)
        self.prices_today = list(prices_today or [])
        self.errors = {}
        self.calls = []

    def __call__(self, url, path):
        self.calls.append(url)
        if url in self.errors:
            raise self.errors[url]
        if url == MTGJSON_PRICES_TODAY_URL:
            day, cards = self.prices_today.pop(0) if len(self.prices_today) > 1 else self.prices_today[0]
            path.write_bytes(prices_xz(day, cards))
            return
        path.write_bytes(self.files[url])
