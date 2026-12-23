"""Observed official industry / index membership, never a guessed sector label.

A snapshot proves what the official file contained when retrieved. It does not
prove historical membership or the publication/effective date of an undated CSV.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime
import csv
import hashlib
import io
import json
from pathlib import Path
import re

from .quote_evidence import utc

MODEL = 'nse-constituents-2026-11-13-v1'
MAX_AGE_DAYS = 7  # explicit operational freshness limit, not an exchange rule
FILES = {
    'Total Market': 'ind_niftytotalmarket_list.csv',
    'IT': 'ind_niftyitlist.csv', 'Bank': 'ind_niftybanklist.csv',
    'Fin Service': 'ind_niftyfinancelist.csv', 'Auto': 'ind_niftyautolist.csv',
    'Pharma': 'ind_niftypharmalist.csv', 'FMCG': 'ind_niftyfmcglist.csv',
    'Metal': 'ind_niftymetallist.csv', 'Realty': 'ind_niftyrealtylist.csv',
    'Media': 'ind_niftymedialist.csv', 'Healthcare': 'ind_niftyhealthcarelist.csv',
    'Consumer Durables': 'ind_niftyconsumerdurableslist.csv',
    'Oil & Gas': 'ind_niftyoilgaslist.csv', 'Chemicals': 'ind_niftyChemicals_list.csv',
    'Cement': 'ind_NiftyCement_list.csv',
}
URLS = {name: 'https://archives.nseindia.com/content/indices/' + file for name, file in FILES.items()}
# NSE's legacy archive mirror does not publish this newly launched basket.
URLS['Cement'] = 'https://www.niftyindices.com/IndexConstituent/' + FILES['Cement']
SEED = Path(__file__).resolve().parents[1] / 'data' / 'sector_identity_snapshot.json'
# Row D37 (23 Dec 2026). One probe of every list from the app's own client:
# archives.nseindia.com answers 200 with NO redirect, so redirects stay off
# (a moved address then fails by name, see `failed_since`). niftyindices.com
# (the Cement list) never answers a client that sends no browser User-Agent:
# the read ran to its time limit on every attempt and answered in under a
# second with this header. The other NSE fetchers already send one.
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/csv,*/*'}
_reader = None


def set_reader(reader):
    global _reader
    _reader = reader


def snapshot():
    """Read once per batch. No network on a decision or page request."""
    return read_snapshot()[0]


def read_snapshot():
    """(lists, where they came from): 'stored' = the refreshed copy in the
    database; 'seed' = the copy shipped with the app because none is stored;
    'store_unreadable' = the same seed because the read failed. A page must
    not describe the third as the second (row D37)."""
    where = 'seed'
    try:
        stored = _reader() if _reader else None
        if stored and stored.get('schema') == 1:
            return stored, 'stored'
    except Exception:
        # A failed store read cannot be called a current observation. The
        # bundled dated source remains useful only until its normal expiry.
        where = 'store_unreadable'
    try:
        return json.loads(SEED.read_text()), where
    except (OSError, ValueError):
        return {}, where


def parse(raw, name, now=None, *, url=None):
    if name not in FILES or len(raw) > 2_000_000:
        raise ValueError('unsupported_source_or_oversized_file')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    if not {'Company Name', 'Industry', 'Symbol', 'Series', 'ISIN Code'}.issubset(reader.fieldnames or []):
        raise ValueError('constituent_columns_missing')
    rows, excluded = {}, []
    for r in reader:
        symbol = str(r.get('Symbol') or '').strip().upper()
        isin = str(r.get('ISIN Code') or '').strip().upper()
        industry = str(r.get('Industry') or '').strip()
        # Official baskets can temporarily contain demerger placeholders and
        # REIT units. Retain their exclusion evidence; do not map them to EQ.
        if isin.startswith('DUM') or r.get('Series') == 'RR':
            excluded.append({'symbol': symbol, 'isin': isin, 'series': r.get('Series'),
                             'reason': 'placeholder_or_non_equity_unit'})
            continue
        if (not re.fullmatch(r'[A-Z0-9&_-]+', symbol) or not re.fullmatch(r'IN[A-Z0-9]{10}', isin)
                or r.get('Series') not in ('EQ', 'BE', 'BZ') or not industry or not r.get('Company Name')):
            raise ValueError('invalid_constituent_row')
        ticker = symbol + '.NS'
        if ticker in rows:
            raise ValueError('duplicate_constituent')
        rows[ticker] = {'company': r['Company Name'].strip(), 'industry': industry, 'isin': isin, 'series': r['Series']}
    minimum = 600 if name == 'Total Market' else 5
    if not minimum <= len(rows) <= (1100 if name == 'Total Market' else 100):
        raise ValueError('incomplete_constituent_file')
    return {'rows': rows, 'url': url or URLS[name], 'sha256': hashlib.sha256(raw).hexdigest(),
            'observed_at': utc(now).isoformat(), 'publication_at': None, 'effective_at': None,
            'source_status': 'observed', 'count': len(rows), 'excluded': excluded}


def refresh(previous, now=None, fetcher=None):
    """Bounded independent sources. Failed source retains its previous timestamp."""
    now = utc(now)
    out = deepcopy(previous or {'schema': 1, 'model': MODEL, 'sources': {}})
    out.update(schema=1, model=MODEL, attempted_at=now.isoformat())
    sources = out.setdefault('sources', {})
    def one(name):
        if fetcher:
            raw = fetcher(URLS[name])
        else:
            import httpx
            # Stream with an explicit size ceiling (Content-Length is not trusted).
            with httpx.stream('GET', URLS[name], timeout=8.0, follow_redirects=False,
                              headers=HEADERS) as response:
                response.raise_for_status()
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > 2_000_000:
                        raise ValueError('oversized_constituent_file')
                    chunks.append(chunk)
                raw = b''.join(chunks)
        return parse(raw, name, now)
    before = (previous or {}).get('attempts') or {}
    attempts = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='sector-identity') as pool:
        futures = {pool.submit(one, name): name for name in URLS}
        for future in as_completed(futures):
            name = futures[future]
            try:
                sources[name] = future.result()
                attempts[name] = {'status': 'observed', 'at': now.isoformat(), 'count': sources[name]['count']}
            except Exception as exc:
                attempts[name] = {'status': 'unavailable', 'at': now.isoformat(), 'error_type': type(exc).__name__,
                                  'retained_observation': sources.get(name, {}).get('observed_at'),
                                  'failed_since': failed_since(before.get(name), now)}
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                if isinstance(status, int):
                    # 301 / 302 here means the address moved (redirects are off).
                    attempts[name]['http_status'] = status
    out['attempts'] = attempts
    return out


def failed_since(previous_attempt, now=None):
    """When this run of failures began: the first failed attempt since the
    last good one. A record written before row D37 carries no start, so its
    own time is the earliest failure known."""
    if isinstance(previous_attempt, dict) and previous_attempt.get('status') == 'unavailable':
        earlier = previous_attempt.get('failed_since') or previous_attempt.get('at')
        if isinstance(earlier, str) and earlier:
            return earlier
    return utc(now).isoformat()


def age_reason(observed_at, now=None):
    """Why a list read at `observed_at` may not be used now; None = it may.
    The one rule `resolve` applies, so a page cannot disagree with it."""
    now = utc(now)
    # Our fetcher records timezone-aware receipt times. A legacy date or
    # naive value cannot prove when a source was observed; do not silently
    # invent UTC for that stored evidence as we do for the engine's clock.
    try:
        stamp = (observed_at if isinstance(observed_at, datetime) else
                 datetime.fromisoformat(str(observed_at).replace('Z', '+00:00')))
        at = utc(stamp) if stamp.tzinfo is not None and stamp.utcoffset() is not None else None
    except (TypeError, ValueError):
        at = None
    return ('source_time_unavailable' if at is None else 'source_observed_in_future' if at > now
            else 'source_stale' if (now-at).total_seconds() > MAX_AGE_DAYS * 86400 else None)


def health(data, now=None):
    """What the data pages print about the lists. No network, no store read:
    the caller hands in the snapshot it already holds."""
    now = utc(now)
    data = data if isinstance(data, dict) else {}
    sources = data.get('sources') if isinstance(data.get('sources'), dict) else {}
    attempts = data.get('attempts') if isinstance(data.get('attempts'), dict) else {}
    rows = []
    for name in FILES:
        seen = sources.get(name) if isinstance(sources.get(name), dict) else {}
        attempt = attempts.get(name) if isinstance(attempts.get(name), dict) else {}
        failing = attempt.get('status') == 'unavailable'
        observed = seen.get('observed_at') or ''
        rows.append({'name': name, 'url': URLS[name], 'observed_at': observed,
                     'usable': bool(observed) and age_reason(observed, now) is None,
                     'last_attempt': attempt.get('at') or '', 'failing': failing,
                     'failed_since': (attempt.get('failed_since') or attempt.get('at') or '') if failing else '',
                     'error_type': (attempt.get('error_type') or '') if failing else '',
                     'http_status': attempt.get('http_status') if failing else None})
    held = [r['observed_at'] for r in rows if r['observed_at']]
    return {'rows': rows, 'total': len(FILES), 'usable': sum(r['usable'] for r in rows),
            'failing': [r for r in rows if r['failing']],
            'never_observed': [r['name'] for r in rows if not r['observed_at']],
            'too_old': [r['name'] for r in rows if r['observed_at'] and not r['usable']],
            'oldest_observation': min(held, default=''), 'newest_observation': max(held, default=''),
            'last_attempt': max((r['last_attempt'] for r in rows), default='')}


def resolve(ticker, data, now=None, *, configured_label=None, instrument_isin=None):
    now = utc(now)
    base = {'ticker': ticker, 'status': 'unknown', 'reason': 'not_in_verified_sources',
            'industry': None, 'isin': None, 'sector_index': None, 'sector_status': 'unknown',
            'configured_label': configured_label, 'instrument_isin': instrument_isin,
            'evaluated_at': now.isoformat(), 'evidence': [], 'max_age_days': MAX_AGE_DAYS,
            'membership_basis': 'observed_current_constituents_not_historical_membership'}
    candidates = []
    for name, src in (data.get('sources') or {}).items():
        row = (src.get('rows') or {}).get(ticker)
        if not row or name not in FILES:
            continue
        reason = age_reason(src.get('observed_at'), now)
        base['evidence'].append({'index': name, 'url': src.get('url'), 'sha256': src.get('sha256'),
                                 'observed_at': src.get('observed_at'), 'publication_at': src.get('publication_at'),
                                 'effective_at': src.get('effective_at'), 'status': reason or 'verified_observation'})
        if reason:
            base['reason'] = reason
        else:
            candidates.append((name, row, src))
    if not candidates:
        return base
    identities = {(r['isin'], r['industry']) for _, r, _ in candidates}
    if len(identities) != 1:
        base['reason'] = 'conflicting_official_identity'
        return base
    isin, industry = next(iter(identities))
    if instrument_isin and instrument_isin != isin:
        base['reason'] = 'instrument_isin_conflict'
        return base
    base.update(status='verified', reason='official_constituent_identity', isin=isin, industry=industry,
                company=candidates[0][1]['company'], instrument_match='matched' if instrument_isin else 'not_supplied')
    names = {name for name, _, _ in candidates if name != 'Total Market'}
    # Explicit narrower-basket choice, not a claim about weighting or historical constituents.
    if 'Bank' in names:
        names.discard('Fin Service')
    if 'Pharma' in names:
        names.discard('Healthcare')
    if len(names) == 1:
        base.update(sector_index=next(iter(names)), sector_status='verified', sector_reason='official_membership',
                    selection_rule='Bank before Financial Services; Pharma before Healthcare; otherwise unique membership')
    else:
        base['sector_reason'] = 'ambiguous_sector_membership' if names else 'no_verified_sector_index_membership'
    return base
