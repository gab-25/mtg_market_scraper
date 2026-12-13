from datetime import date, timedelta
from decimal import Decimal

from mtg_market_scraper.backfill import backfill
from mtg_market_scraper.store import CardRow, PriceRow, insert_prices, upsert_cards
from conftest import sql
from fakes import FakeMtgjson

TODAY = date(2026, 11, 4)


def ramp(start, days, step):
    """{day: price} over `days` days ending yesterday, rising by `step` a day."""
    return {str(TODAY - timedelta(days=days - i)): start + i * step for i in range(days)}


def test_backfill_fills_missing_days_adds_cards_and_computes_rising(session):
    upsert_cards(session, [CardRow(1, 'Rising (V.1)', 6000)])
    imported_day = TODAY - timedelta(days=2)
    insert_prices(session, imported_day, [PriceRow(1, trend=Decimal('99'), low=Decimal('98'))])
    session.commit()
    fake = FakeMtgjson(
        identifiers=[('u1', '1'), ('u1-foil', '1'), ('u2', '2')],
        cards=[('u1', 'Rising', 'BLB'), ('u1-foil', 'Rising', 'BLB'), ('u2', 'Etched', 'BLB'), ('u9', 'Nine', 'BLB')],
        sets=[('BLB', '10', 'Bloomburrow', '')],
        all_prices={
            'u1': {'normal': {**ramp(10, 56, 0.1), str(TODAY): 50.0}},  # today is left to the sync
            'u1-foil': {'foil': {str(TODAY - timedelta(days=1)): 30.0}},  # another uuid, same product
            'u2': {'etched': {str(TODAY - timedelta(days=1)): 5.0}},
            'u9': {'normal': ramp(10, 3, 1)},  # no mcmId
        })

    inserted = backfill(session, TODAY, fetch=fake)

    assert inserted == 56  # card 1 on 55 days (one already imported) + card 2 on one day
    assert sql(session, 'SELECT count(*) FROM price WHERE day = %s', (TODAY,)).scalar() == 0
    assert sql(session, 'SELECT trend, low FROM price WHERE day = %s', (imported_day,)).fetchone() == (
        Decimal('99.00'), Decimal('98.00'))
    yesterday = sql(session, 'SELECT id_product, trend, trend_foil, low FROM price WHERE day = %s ORDER BY 1',
                    (TODAY - timedelta(days=1),)).fetchall()
    assert yesterday == [(1, Decimal('15.50'), Decimal('30.00'), None), (2, None, Decimal('5.00'), None)]
    assert sql(session, 'SELECT id_product, name, id_expansion FROM card ORDER BY 1').fetchall() == [
        (1, 'Rising (V.1)', 6000), (2, 'Etched', 10)]
    assert sql(session, 'SELECT name FROM expansion WHERE id_expansion = 10').scalar() == 'Bloomburrow'
    assert sql(session, 'SELECT count(*) FROM rising WHERE id_product = 1 AND NOT foil').scalar() > 0

    assert backfill(session, TODAY, fetch=fake) == 0


def test_backfill_prefers_foil_over_etched(session):
    day = str(TODAY - timedelta(days=1))
    fake = FakeMtgjson(identifiers=[('a', '1'), ('b', '1')], cards=[('a', 'Card', 'X'), ('b', 'Card', 'X')],
                       all_prices={'a': {'etched': {day: 8.0}}, 'b': {'foil': {day: 6.0}}})
    backfill(session, TODAY, fetch=fake)
    assert sql(session, 'SELECT trend_foil FROM price').scalar() == Decimal('6.00')
