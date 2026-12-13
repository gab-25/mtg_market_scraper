import gzip
import json
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest

from mtg_market_scraper import __main__ as cli
from mtg_market_scraper.config import MTGJSON_PRICES_TODAY_URL, MTGJSON_SETS_URL
from mtg_market_scraper.sync import reimport, sync
from conftest import sql
from fakes import FakeMtgjson

TODAY = date(2026, 11, 1)
YESTERDAY = TODAY - timedelta(days=1)


def prices(day):
    return (day, {
        'u1': {'normal': {str(day): 1.5}, 'foil': {str(day): 3.0}},
        'u1b': {'normal': {str(day): 1.5}},  # the back face of product 1
        'u2': {'etched': {str(day): 2.5}},
        'u9': {'normal': {str(day): 50.0}},  # no mcmId
    })


@pytest.fixture
def fake():
    return FakeMtgjson(
        identifiers=[('u1', '1', '100'), ('u1b', '1', '100'), ('u2', '2')],
        cards=[('u1b', 'One // Back', 'BLB', 'b'), ('u1', 'One // Back', 'BLB', 'a'), ('u2', 'Two', 'BLB'),
               ('u9', 'Nine', 'BLB')],
        sets=[('BLB', '10', 'Bloomburrow (MTGJSON)', '11')],
        prices_today=[prices(TODAY)],
    )


@pytest.fixture(autouse=True)
def no_overrides(monkeypatch):
    """The repo's expansion_overrides.json would add its own names to every sync."""
    from mtg_market_scraper import expansions
    monkeypatch.setattr(expansions, 'load_overrides', dict)


@pytest.fixture
def sleeps():
    return []


def run(session, tmp_path, fake, sleeps):
    return sync(session, TODAY, tmp_path, fetch=fake, sleep=sleeps.append)


def names(session):
    return dict(sql(session, 'SELECT id_expansion, name FROM expansion').fetchall())


def runs(session):
    return sql(session, 'SELECT status FROM import_run ORDER BY id').fetchall()


def count_prices(session):
    return sql(session, 'SELECT count(*) FROM price').fetchone()[0]


def test_sync_imports_and_archives(session, tmp_path, fake, sleeps):
    assert run(session, tmp_path, fake, sleeps) is True
    assert sleeps == []
    assert sorted(p.name for p in (tmp_path / '2026-11-01').iterdir()) == [
        'AllPricesToday.json.xz', 'cards.json.gz', 'mtgjson_sets.json.gz']
    assert sql(session, 'SELECT status, guide_date, cards, prices FROM import_run').fetchall() == [
        ('ok', TODAY, 2, 2)]
    assert sql(session, 'SELECT id_product, trend, trend_foil, low FROM price ORDER BY 1').fetchall() == [
        (1, Decimal('1.50'), Decimal('3.00'), None), (2, None, Decimal('2.50'), None)]
    assert sql(session, 'SELECT id_product, name, id_expansion, id_metacard FROM card ORDER BY 1').fetchall() == [
        (1, 'One // Back', 10, 100), (2, 'Two', 10, None)]
    assert names(session) == {10: 'Bloomburrow (MTGJSON)', 11: 'Bloomburrow (MTGJSON): Extras'}
    archived = json.loads(gzip.decompress((tmp_path / '2026-11-01' / 'cards.json.gz').read_bytes()))
    assert archived['mcm'] == {'u1': 1, 'u1b': 1, 'u2': 2}


def test_existing_cards_keep_their_cardmarket_names(session, tmp_path, fake, sleeps):
    sql(session, "INSERT INTO card (id_product, name, id_expansion) VALUES (1, 'One (V.1)', 6000)")
    session.commit()
    run(session, tmp_path, fake, sleeps)
    assert sql(session, 'SELECT name, id_expansion FROM card WHERE id_product = 1').fetchone() == ('One (V.1)', 6000)


def test_prices_not_ready_count_as_attempts(session, tmp_path, fake, sleeps):
    yesterday = FakeMtgjson(identifiers=[('u1', '1')], cards=[('u1', 'One', 'BLB')], prices_today=[prices(YESTERDAY)])
    sync(session, YESTERDAY, tmp_path, fetch=yesterday, sleep=sleeps.append)
    fake.prices_today = [prices(YESTERDAY), prices(YESTERDAY), prices(TODAY)]
    assert run(session, tmp_path, fake, sleeps) is True
    assert sleeps == [900, 900]
    assert runs(session) == [('ok',), ('failed',), ('failed',), ('ok',)]


def test_late_prices_of_a_missing_day_are_imported(session, tmp_path, fake, sleeps):
    """Yesterday's prices, published too late for yesterday's sync, are still imported under their own day."""
    fake.prices_today = [prices(YESTERDAY), prices(YESTERDAY), prices(TODAY)]
    assert run(session, tmp_path, fake, sleeps) is True
    assert sleeps == [900, 900]
    assert sql(session, 'SELECT status, guide_date FROM import_run ORDER BY id').fetchall() == [
        ('ok', YESTERDAY), ('failed', None), ('ok', TODAY)]
    assert sql(session, 'SELECT day, count(*) FROM price GROUP BY day ORDER BY day').fetchall() == [
        (YESTERDAY, 2), (TODAY, 2)]
    assert (tmp_path / '2026-10-31' / 'AllPricesToday.json.xz').exists()


def test_late_prices_alone_do_not_finish_today(session, tmp_path, fake, sleeps):
    fake.prices_today = [prices(YESTERDAY)]
    assert run(session, tmp_path, fake, sleeps) is False
    assert sql(session, 'SELECT status, guide_date FROM import_run ORDER BY id').fetchall() == [
        ('ok', YESTERDAY), ('failed', None), ('failed', None), ('failed', None)]


def test_late_prices_older_than_stored_prices_keep_rising_and_names(session, tmp_path, fake, sleeps, monkeypatch):
    """A day older than the latest prices stored (e.g. backfilled) must not roll rising or names back."""
    sql(session, "INSERT INTO price (day, id_product, trend) VALUES (%s, 1, 1.0)", (TODAY,))
    sql(session, "INSERT INTO expansion (id_expansion, name) VALUES (10, 'Kept')")
    session.commit()
    fake.prices_today = [prices(YESTERDAY)]
    calls = []
    from mtg_market_scraper import sync as sync_module
    monkeypatch.setattr(sync_module, 'compute_rising', lambda session, as_of: calls.append(as_of))
    run(session, tmp_path, fake, sleeps)
    assert calls == []
    assert names(session)[10] == 'Kept'
    assert sql(session, 'SELECT count(*) FROM price WHERE day = %s', (YESTERDAY,)).fetchone()[0] == 2


def test_failing_import_gets_four_attempts(session, tmp_path, fake, sleeps):
    fake.errors[MTGJSON_PRICES_TODAY_URL] = httpx.ConnectError('network down')
    assert run(session, tmp_path, fake, sleeps) is False
    assert sleeps == [900, 900, 900]
    rows = sql(session, 'SELECT attempt, status, error FROM import_run ORDER BY id').fetchall()
    assert [(a, s) for a, s, _ in rows] == [(1, 'failed'), (2, 'failed'), (3, 'failed'), (4, 'failed')]
    assert all('network down' in e for _, _, e in rows)
    assert count_prices(session) == 0


def test_failing_catalogue_download_fails_the_attempt(session, tmp_path, fake, sleeps):
    fake.errors[MTGJSON_SETS_URL] = httpx.ConnectError('nope')
    assert run(session, tmp_path, fake, sleeps) is False
    assert count_prices(session) == 0


def test_rerun_same_day_is_noop(session, tmp_path, fake, sleeps):
    run(session, tmp_path, fake, sleeps)
    fake.calls.clear()
    assert run(session, tmp_path, fake, sleeps) is True
    assert fake.calls == []
    assert count_prices(session) == 2


def test_expansion_failure_does_not_fail_import(session, tmp_path, fake, sleeps, monkeypatch):
    from mtg_market_scraper import sync as sync_module

    def broken(session, sets):
        raise RuntimeError('nope')

    monkeypatch.setattr(sync_module, 'refresh_expansions', broken)
    assert run(session, tmp_path, fake, sleeps) is True
    assert runs(session) == [('ok',)]
    assert count_prices(session) == 2


def test_reimport_from_archive(session, tmp_path, fake, sleeps):
    run(session, tmp_path, fake, sleeps)
    sql(session, 'UPDATE price SET trend = 999')
    sql(session, 'UPDATE expansion SET name = NULL')
    session.commit()
    fake.calls.clear()
    result = reimport(session, TODAY, tmp_path)
    assert result.prices == 2 and fake.calls == []
    assert sql(session, 'SELECT trend FROM price WHERE id_product = 1').fetchone()[0] == Decimal('1.50')
    assert names(session)[10] == 'Bloomburrow (MTGJSON)'


def test_reimport_without_archived_sets_leaves_names_alone(session, tmp_path, fake, sleeps):
    run(session, tmp_path, fake, sleeps)
    (tmp_path / '2026-11-01' / 'mtgjson_sets.json.gz').unlink()
    sql(session, "UPDATE expansion SET name = 'Kept'")
    session.commit()
    reimport(session, TODAY, tmp_path)
    assert set(names(session).values()) == {'Kept'}


def test_reimport_of_a_cardmarket_day_is_refused(session, tmp_path):
    (tmp_path / '2026-11-01').mkdir()
    (tmp_path / '2026-11-01' / 'price_guide.json.gz').write_bytes(gzip.compress(b'{}'))
    with pytest.raises(FileNotFoundError, match='No MTGJSON prices archived for 2026-11-01'):
        reimport(session, TODAY, tmp_path)


def test_cli_exit_code(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused')
    monkeypatch.setattr(cli, 'connect', lambda url: None)
    monkeypatch.setattr(cli, 'migrate', lambda session: None)
    monkeypatch.setattr(cli, 'sync', lambda *a, **k: False)
    with pytest.raises(SystemExit) as exc:
        cli.main(['sync'])
    assert exc.value.code == 1


def test_rerun_retries_a_day_whose_rising_failed(session, tmp_path, fake, sleeps, monkeypatch):
    from mtg_market_scraper import sync as sync_module
    real = sync_module.compute_rising

    def broken(session, as_of):
        raise RuntimeError('statement timeout')

    monkeypatch.setattr(sync_module, 'compute_rising', broken)
    assert run(session, tmp_path, fake, sleeps) is False
    assert runs(session) == [('failed',)] * 4

    monkeypatch.setattr(sync_module, 'compute_rising', real)
    assert run(session, tmp_path, fake, sleeps) is True
    assert runs(session)[-1] == ('ok',)
    assert count_prices(session) == 2
