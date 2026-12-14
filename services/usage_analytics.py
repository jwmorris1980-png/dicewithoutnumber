"""Aggregate operational metrics; no raw identity, content, or actor/event joins."""
from collections import OrderedDict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import threading
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo('America/Los_Angeles')
OUTCOMES = ('returned', 'failed', 'rejected')


def utcnow():
    return datetime.now(timezone.utc)


@dataclass
class Receipt:
    day: str
    token: str
    outcome: str = 'unknown'


class UsageAnalytics:
    def __init__(self, path, clock=utcnow):
        self.path = Path(path).resolve()
        self.clock = clock
        self.lock = threading.RLock()
        self.receipts = OrderedDict()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS usage_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS usage_keys (day TEXT PRIMARY KEY, secret BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS usage_people (day TEXT, token TEXT, PRIMARY KEY(day, token));
                CREATE TABLE IF NOT EXISTS usage_events (
                    day TEXT, token TEXT, outcome TEXT NOT NULL, PRIMARY KEY(day, token));
                CREATE TABLE IF NOT EXISTS usage_daily (
                    day TEXT PRIMARY KEY, users INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, returned INTEGER NOT NULL DEFAULT 0,
                    failed INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS usage_features (
                    day TEXT, feature TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(day, feature));
                CREATE TABLE IF NOT EXISTS usage_gaps (start REAL, end REAL);
            ''')
            db.execute('INSERT OR IGNORE INTO usage_meta VALUES (?,?)', ('started', str(clock().timestamp())))
        self.heartbeat()

    @contextmanager
    def transaction(self):
        with self.lock, closing(sqlite3.connect(self.path, timeout=2)) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                yield db

    def _cleanup(self, db, now):
        today = now.astimezone(PACIFIC).date()
        cutoff = (today - timedelta(days=29)).isoformat()
        for table in ('usage_keys', 'usage_people', 'usage_events'):
            db.execute(f'DELETE FROM {table} WHERE day <> ?', (today.isoformat(),))
        for table in ('usage_daily', 'usage_features'):
            db.execute(f'DELETE FROM {table} WHERE day < ?', (cutoff,))
        cutoff_time = datetime.combine(today - timedelta(days=29), datetime.min.time(), PACIFIC).timestamp()
        db.execute('DELETE FROM usage_gaps WHERE end < ?', (cutoff_time,))
        for key in list(self.receipts):
            if key[0] < (today - timedelta(days=1)).isoformat():
                self.receipts.pop(key)

    def heartbeat(self, healthy=True):
        with self.transaction() as db:
            now = self.clock()
            self._cleanup(db, now)
            previous = db.execute("SELECT value FROM usage_meta WHERE key='heartbeat'").fetchone()
            if previous and now.timestamp() - float(previous[0]) > 90:
                db.execute('INSERT INTO usage_gaps VALUES (?,?)', (float(previous[0]), now.timestamp()))
            if not healthy:
                db.execute('INSERT INTO usage_gaps VALUES (?,?)', (now.timestamp() - 30, now.timestamp()))
            db.execute('INSERT OR REPLACE INTO usage_meta VALUES (?,?)', ('heartbeat', str(now.timestamp())))
            db.execute('INSERT OR REPLACE INTO usage_meta VALUES (?,?)', ('healthy', str(int(healthy))))

    def begin(self, actor, event, feature):
        """Feature must come from registered command metadata, never arguments."""
        if not isinstance(feature, str) or len(feature) > 80:
            raise ValueError('Invalid feature label')
        with self.transaction() as db:
            now = self.clock()
            day = now.astimezone(PACIFIC).date().isoformat()
            self._cleanup(db, now)
            db.execute('INSERT OR IGNORE INTO usage_keys VALUES (?,?)', (day, secrets.token_bytes(32)))
            secret = db.execute('SELECT secret FROM usage_keys WHERE day=?', (day,)).fetchone()[0]
            def token(kind, value):
                return hmac.new(secret, f'{kind}:{value}'.encode(), hashlib.sha256).hexdigest()
            event_token = token('event', event)
            key = (day, event_token)
            existing = db.execute('SELECT outcome FROM usage_events WHERE day=? AND token=?', key).fetchone()
            if not existing:
                db.execute('INSERT INTO usage_events VALUES (?,?,?)', (*key, 'unknown'))
                unique = db.execute('INSERT OR IGNORE INTO usage_people VALUES (?,?)', (day, token('person', actor))).rowcount
                db.execute('INSERT OR IGNORE INTO usage_daily(day) VALUES (?)', (day,))
                db.execute('UPDATE usage_daily SET users=users+?, attempts=attempts+1 WHERE day=?', (unique, day))
                db.execute('INSERT INTO usage_features VALUES (?,?,1) ON CONFLICT(day,feature) DO UPDATE SET attempts=attempts+1', (day, feature))
            if key not in self.receipts:
                self.receipts[key] = Receipt(day, event_token, existing[0] if existing else 'unknown')
                if len(self.receipts) > 10000:
                    self.receipts.popitem(last=False)
            return self.receipts[key]

    def finish(self, receipt, outcome):
        if receipt is None or outcome not in OUTCOMES:
            return
        with self.transaction() as db:
            now = self.clock()
            self._cleanup(db, now)
            row = db.execute('SELECT outcome FROM usage_events WHERE day=? AND token=?', (receipt.day, receipt.token)).fetchone()
            previous = row[0] if row else receipt.outcome
            if previous != 'unknown':
                return
            # An in-flight receipt can finish yesterday's aggregate without restoring its daily key.
            db.execute(f'UPDATE usage_daily SET {outcome}={outcome}+1 WHERE day=?', (receipt.day,))
            if row:
                db.execute('UPDATE usage_events SET outcome=? WHERE day=? AND token=?', (outcome, receipt.day, receipt.token))
            receipt.outcome = outcome


def read_report(path, now=None):
    """Never creates a database, tables, identities, or diagnostic events."""
    now = now or utcnow()
    path = Path(path).resolve()
    if not path.is_file():
        return {'available': False}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='usage_meta'").fetchone():
            return {'available': False}
        meta = {r['key']: r['value'] for r in db.execute('SELECT * FROM usage_meta')}
        started = datetime.fromtimestamp(float(meta['started']), timezone.utc)
        heartbeat = float(meta.get('heartbeat', 0))
        rows = {r['day']: dict(r) for r in db.execute('SELECT * FROM usage_daily')}
        gaps = [tuple(r) for r in db.execute('SELECT start,end FROM usage_gaps')]
        if now.timestamp() - heartbeat > 90 or meta.get('healthy') != '1':
            gaps.append((heartbeat, now.timestamp()))
        today = now.astimezone(PACIFIC).date()
        days = []
        for i in range(29, -1, -1):
            day = today - timedelta(days=i)
            begin = datetime.combine(day, datetime.min.time(), PACIFIC)
            end = datetime.combine(day + timedelta(days=1), datetime.min.time(), PACIFIC)
            coverage = 'tracked'
            if end <= started:
                coverage = 'not tracked'
            elif day == today or begin < started or any(a < end.timestamp() and b > begin.timestamp() for a,b in gaps):
                coverage = 'partial/gap'
            row = rows.get(day.isoformat(), {'day': day.isoformat(), 'users': 0, 'attempts': 0, 'returned': 0, 'failed': 0, 'rejected': 0})
            row['coverage'] = coverage
            row['unknown'] = max(0, row['attempts'] - sum(row[s] for s in OUTCOMES))
            days.append(row)
        features = [dict(r) for r in db.execute('SELECT feature,attempts FROM usage_features WHERE day=? ORDER BY attempts DESC, feature LIMIT 10', (today.isoformat(),))]
    return {'available': True, 'started': started.astimezone(PACIFIC).isoformat(),
            'healthy': now.timestamp() - heartbeat <= 90 and meta.get('healthy') == '1',
            'days': days, 'top_today': features}


def format_report(report):
    if not report.get('available'):
        return 'Usage collection is not available yet; this is not a zero-user count.'
    today = report['days'][-1]
    lines = ['DICE usage — Pacific time (owner/testing excluded)',
             f"Today so far: {today['users']} distinct accounts; {today['attempts']} command attempts.",
             f"Returned: {today['returned']} | Failed: {today['failed']} | Rejected: {today['rejected']} | Pending/unknown: {today['unknown']}",
             'Returned means the handler finished, not that its result was validated.',
             f"Collection started: {report['started']}",
             'Collection status: ' + ('healthy' if report['healthy'] else 'degraded; counts may be incomplete'),
             'Top features today: ' + (', '.join(f"{r['feature']} ({r['attempts']})" for r in report['top_today']) or 'none recorded'),
             'Daily trend: date | accounts | attempts | coverage']
    for row in report['days']:
        if row['coverage'] == 'not tracked':
            lines.append(f"{row['day']} | not tracked")
        else:
            lines.append(f"{row['day']} | {row['users']} | {row['attempts']} | {row['coverage']}")
    lines.extend(['Coverage: Discord commands, personal shortcuts, Roll Again; no web/voice.',
                  'Daily accounts cannot be added together to obtain monthly unique users.'])
    return '\n'.join(lines)
