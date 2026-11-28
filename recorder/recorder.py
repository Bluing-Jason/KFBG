"""Local snapshot recorder. No network, device credentials or device commands."""
import argparse
import json
import logging
import time
from pathlib import Path
import availability


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--snapshot',default='/var/lib/kfbg-lora-monitor/status.json')
    p.add_argument('--db',default=availability.DB_PATH)
    p.add_argument('--once',action='store_true')
    args = p.parse_args()
    availability.initialize(args.db)
    while True:
        try:
            source = Path(args.snapshot)
            snapshot = json.loads(source.read_text('utf-8')) if source.stat().st_size < 2_000_000 else {}
            if not isinstance(snapshot,dict):
                snapshot={}
        except (OSError,ValueError):
            snapshot={}
        try:
            availability.tick(snapshot,args.db)
        except Exception:
            logging.exception('Availability snapshot could not be recorded')
            if args.once:
                raise
        if args.once:
            break
        time.sleep(5)


if __name__ == '__main__':
    main()
