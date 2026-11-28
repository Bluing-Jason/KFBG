#!/usr/bin/env python3
"""Root-owned VPS collector. Credentials stay in local files, never in argv/logs."""
import argparse
import logging
import time
from pathlib import Path

import mesh_bridge as bridge


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    cfg = bridge.load_config(args.config)
    http = bridge.HTTP()
    box = bridge.Outbox(cfg['outbox_file'], cfg['max_queue_rows'])
    try:
        while True:
            started = time.monotonic()
            try:
                token = Path(cfg['gateway_token_file']).read_text().strip()
                if not token:
                    raise ValueError('empty gateway token')
                bridge.run_cycle(cfg, box, http, bridge.read_token(cfg), token)
            except (OSError, ValueError):
                logging.warning('Collector deferred; check local configuration and credentials')
            if args.once:
                return
            time.sleep(max(1, cfg['poll_seconds'] - (time.monotonic() - started)))
    finally:
        box.db.close()


if __name__ == '__main__':
    main()
