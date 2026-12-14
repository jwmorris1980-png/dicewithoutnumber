import concurrent.futures
from datetime import datetime, timezone, timedelta
import sqlite3

from services.usage_analytics import UsageAnalytics, read_report


def test_unique_events_restart_and_no_raw_identity(tmp_path):
    now = datetime(2026, 10, 16, 20, tzinfo=timezone.utc)
    path = tmp_path / 'usage.db'
    service = UsageAnalytics(path, clock=lambda: now)
    for event in ('111111111111111111', '222222222222222222'):
        service.begin('987654321987654321', event, 'roll')
    service.begin('888888888888888888', '333333333333333333', 'ask')
    again = UsageAnalytics(path, clock=lambda: now)
    again.begin('987654321987654321', '111111111111111111', 'roll')
    report = read_report(path, now=now)
    assert report['days'][-1]['users'] == 2
    assert report['days'][-1]['attempts'] == 3
    with sqlite3.connect(path) as db:
        dump = '\n'.join(db.iterdump())
    assert '987654321987654321' not in dump
    assert '111111111111111111' not in dump


def test_concurrency_outcomes_and_midnight(tmp_path):
    now = [datetime(2026, 10, 17, 6, 59, tzinfo=timezone.utc)]
    service = UsageAnalytics(tmp_path / 'usage.db', clock=lambda: now[0])
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        receipts = list(pool.map(lambda _: service.begin(123, 456, 'roll'), range(20)))
    assert len({id(x) for x in receipts}) == 1
    now[0] += timedelta(minutes=2)
    service.heartbeat()
    service.finish(receipts[0], 'returned')
    service.finish(receipts[-1], 'returned')
    report = read_report(service.path, now=now[0])
    yesterday = report['days'][-2]
    assert (yesterday['users'], yesterday['attempts'], yesterday['returned']) == (1, 1, 1)
    with sqlite3.connect(service.path) as db:
        assert db.execute('SELECT COUNT(*) FROM usage_keys').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM usage_people').fetchone()[0] == 0
    service.begin(123, 789, 'roll')
    assert read_report(service.path, now=now[0])['days'][-1]['users'] == 1


def test_dst_retention_and_missing_coverage(tmp_path):
    now = [datetime(2026, 11, 1, 8, 30, tzinfo=timezone.utc)]
    service = UsageAnalytics(tmp_path / 'usage.db', clock=lambda: now[0])
    service.begin(1, 1, 'roll')
    now[0] += timedelta(hours=1)  # Repeated 01:30 local time on DST end.
    service.heartbeat()
    service.begin(1, 2, 'roll')
    report = read_report(service.path, now=now[0])
    assert report['days'][-1]['users'] == 1
    assert report['days'][-1]['coverage'] == 'partial/gap'
    assert report['days'][-2]['coverage'] == 'not tracked'
    now[0] += timedelta(days=31)
    service.heartbeat()
    with sqlite3.connect(service.path) as db:
        assert db.execute('SELECT COUNT(*) FROM usage_daily').fetchone()[0] == 0
    assert len(read_report(service.path, now=now[0])['days']) == 30


def test_read_only_report_does_not_create_database(tmp_path):
    path = tmp_path / 'absent.db'
    assert read_report(path)['available'] is False
    assert not path.exists()
