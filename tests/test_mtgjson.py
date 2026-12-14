from datetime import date
from decimal import Decimal

import httpx
import pytest

from mtg_market_scraper import mtgjson
from mtg_market_scraper.mtgjson import day_prices, prices_date, price_rows, read_cards, read_identifiers
from mtg_market_scraper.store import CardRow, PriceRow
from fakes import cards_csv, identifiers_csv, prices_xz


def test_read_identifiers(tmp_path):
    path = tmp_path / 'ids.csv.gz'
    path.write_bytes(identifiers_csv([('u1', '10', '7'), ('u2', ''), ('u3', '30')]))
    assert read_identifiers([path]) == {'u1': (10, 7), 'u3': (30, None)}


def test_read_cards_names_a_product_after_its_front_face(tmp_path):
    path = tmp_path / 'cards.csv.gz'
    path.write_bytes(cards_csv([
        ('b', 'Front // Back', 'BLB', 'b'), ('a', 'Front // Back', 'BLB', 'a'),
        ('t', 'Token', 'TBLB'), ('x', 'No Cardmarket id', 'BLB'),
    ]))
    identifiers = {'a': (1, 9), 'b': (1, 9), 't': (2, None)}
    sets = [{'code': 'BLB', 'mcmId': '10'}, {'code': 'TBLB', 'mcmId': ''}]
    assert read_cards([path], identifiers, sets) == [CardRow(1, 'Front // Back', 10, 9), CardRow(2, 'Token', None)]


def test_prices_date_and_rows(tmp_path):
    path = tmp_path / 'AllPricesToday.json.xz'
    path.write_bytes(prices_xz('2026-11-02', {
        'u1': {'normal': {'2026-11-02': 1.5}, 'foil': {'2026-11-02': 3.0}, 'other': {'2026-11-02': 9.0}},
        'u2': {'normal': {'2026-11-02': 7.0}},  # product not wanted
        'u3': {'normal': {'2026-11-02': 7.0}},  # no mcmId
    }))
    assert prices_date(path) == date(2026, 11, 2)
    rows = list(price_rows(path, {'u1': 10, 'u2': 20}, {10}, lambda day: True))
    assert sorted(rows) == [(10, '2026-11-02', False, 0, 1.5), (10, '2026-11-02', True, 0, 3.0)]


def test_day_prices_foil_beats_etched_then_the_lowest_wins():
    rows = [(1, 'd', True, 1, 2.0), (1, 'd', True, 0, 6.0), (1, 'd', True, 0, 5.0),
            (1, 'd', False, 0, 1.234), (2, 'd', True, 1, 4.0)]
    assert day_prices(rows) == [PriceRow(1, trend=Decimal('1.23'), trend_foil=Decimal('5.00')),
                                PriceRow(2, trend_foil=Decimal('4.00'))]


def test_download_retries_5xx_not_4xx(monkeypatch, tmp_path):
    monkeypatch.setattr(mtgjson.time, 'sleep', lambda s: None)
    calls = []

    def handler(responses):
        def handle(request):
            calls.append(request.url)
            return responses.pop(0)
        return handle

    path = tmp_path / 'file'
    monkeypatch.setattr(mtgjson, 'TRANSPORT', httpx.MockTransport(handler([httpx.Response(503), httpx.Response(200, content=b'ok')])))
    mtgjson.download('https://example.test/a', path)
    assert path.read_bytes() == b'ok' and len(calls) == 2

    calls.clear()
    monkeypatch.setattr(mtgjson, 'TRANSPORT', httpx.MockTransport(handler([httpx.Response(404)])))
    with pytest.raises(httpx.HTTPStatusError):
        mtgjson.download('https://example.test/b', path)
    assert len(calls) == 1
