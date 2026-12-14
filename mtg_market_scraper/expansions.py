"""Expansion names, from MTGJSON's sets and from expansion_overrides.json.

A card carries only Cardmarket's expansion id. MTGJSON's sets give Cardmarket's own name for most real
sets (mcmId -> mcmName, and mcmIdExtras -> "<name>: Extras"). Names MTGJSON does not give (some promos,
Secret Lair, ...) can be set by hand in expansion_overrides.json, which wins over MTGJSON. A name stored
earlier (e.g. derived from Cardmarket's sealed products) is kept until one of them gives another.
"""

import csv
import gzip
import io
import json
from importlib.resources import files

from sqlalchemy.dialects.postgresql import insert

from .models import Expansion

SET_COLUMNS = ('code', 'mcmId', 'mcmIdExtras', 'mcmName')


def read_sets(raw):
    """MTGJSON's gzipped sets CSV -> one {code, mcmId, mcmIdExtras, mcmName} dict per set (strings, maybe empty)."""
    rows = csv.DictReader(io.StringIO(gzip.decompress(raw).decode()))
    return [{col: row.get(col) or '' for col in SET_COLUMNS} for row in rows]


def mtgjson_names(sets):
    """Map idExpansion -> Cardmarket's name, for the sets MTGJSON links to Cardmarket."""
    names = {}
    for s in sets:
        if not (s['mcmId'] and s['mcmName']):
            continue
        names[int(s['mcmId'])] = s['mcmName']
        if s['mcmIdExtras']:
            names[int(s['mcmIdExtras'])] = f"{s['mcmName']}: Extras"
    return names


def load_overrides():
    data = json.loads((files('mtg_market_scraper') / 'expansion_overrides.json').read_text())
    return {int(k): v for k, v in data.items()}


def refresh_expansions(session, sets):
    """Store the names (overrides, then MTGJSON); returns how many were named."""
    names = mtgjson_names(sets) | load_overrides()
    if names:
        stmt = insert(Expansion)
        session.execute(
            stmt.on_conflict_do_update(index_elements=[Expansion.id_expansion],
                                       set_={'name': stmt.excluded.name}),
            [{'id_expansion': exp, 'name': name} for exp, name in names.items()],
        )
    session.commit()
    return len(names)
