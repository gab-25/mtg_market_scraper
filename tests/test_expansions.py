import gzip

from mtg_market_scraper import expansions
from mtg_market_scraper.expansions import mtgjson_names, read_sets, refresh_expansions
from conftest import sql


def mtgjson_set(mcm_id, name, extras='', code=''):
    return {'code': code, 'mcmId': str(mcm_id), 'mcmIdExtras': str(extras), 'mcmName': name}


def test_load_overrides_reads_repo_file():
    assert isinstance(expansions.load_overrides(), dict)


def test_read_sets_keeps_the_cardmarket_columns():
    raw = gzip.compress(
        b'code,name,mcmId,mcmName,mcmIdExtras\n'
        b'BLB,Bloomburrow,5658,Bloomburrow,5659\n'
        b'PBLB,Bloomburrow Promos,,,\n')
    assert read_sets(raw) == [mtgjson_set(5658, 'Bloomburrow', 5659, 'BLB'), mtgjson_set('', '', code='PBLB')]


def test_mtgjson_names_include_the_extras_expansion():
    names = mtgjson_names([
        mtgjson_set(5658, 'Bloomburrow', 5659),
        mtgjson_set(74, 'Tenth Edition'),
        mtgjson_set('', ''),
    ])
    assert names == {5658: 'Bloomburrow', 5659: 'Bloomburrow: Extras', 74: 'Tenth Edition'}


def test_overrides_beat_mtgjson_and_other_names_are_kept(session, monkeypatch):
    monkeypatch.setattr(expansions, 'load_overrides', lambda: {3: 'Hand-fixed'})
    sql(session, "INSERT INTO expansion (id_expansion, name) VALUES (2, 'From sealed products'), (42, NULL)")
    count = refresh_expansions(session, [mtgjson_set(1, 'Bloomburrow (MTGJSON)'), mtgjson_set(3, 'Promos')])
    rows = dict(sql(session, "SELECT id_expansion, name FROM expansion").fetchall())
    assert rows == {1: 'Bloomburrow (MTGJSON)', 2: 'From sealed products', 3: 'Hand-fixed', 42: None}
    assert count == 2
