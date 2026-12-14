"""Print aggregate usage read-only, without connecting to Discord."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.usage_analytics import read_report, format_report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default='data/bot_database.db')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    report = read_report(args.db)
    print(json.dumps(report, indent=2) if args.json else format_report(report))


if __name__ == '__main__':
    main()
