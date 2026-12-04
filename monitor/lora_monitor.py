"""Read-only VPS monitor. Reads a root-only token and publishes allowlisted state."""
import argparse
import http.client
import json
import os
import queue
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from lora_status import POLL_SECONDS, read_snapshot, sanitize, stamp


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_api(endpoint, token_file, timeout=4):
    base = os.environ.get("KFBG_LORA_API_URL", "http://127.0.0.1:47391").rstrip("/")
    if base not in ("http://127.0.0.1:47391", "http://localhost:47391",
                    "http://127.0.0.1:47392", "http://localhost:47392"):
        raise ValueError("API URL must be an approved loopback listener")
    if endpoint not in ("status", "buttons", "sensors", "nodes", "events"):
        raise ValueError("read-only endpoint required")
    token = Path(token_file).read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("invalid token file")
    request = urllib.request.Request(base + "/v1/" + endpoint,
                                     headers={"Authorization": "Bearer " + token,
                                              "Host": "127.0.0.1:47391"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    return opener.open(request, timeout=timeout)


def read_api(endpoint, token_file):
    with open_api(endpoint, token_file) as response:
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError("oversized response")
        return sanitize(endpoint, json.loads(body))


def poll(previous, fetch, requested=("status", "buttons", "sensors", "nodes")):
    endpoints = dict(previous.get("endpoints") or {})
    last_connected = previous.get("last_base_connected_at")
    for endpoint in requested:
        old = (previous.get("endpoints") or {}).get(endpoint) or {}
        entry = {"ok": False, "data": old.get("data"), "last_success_at": old.get("last_success_at")}
        try:
            entry["data"] = fetch(endpoint)
            entry.update(ok=True, last_success_at=stamp(), error=None)
            if endpoint == "status" and entry["data"].get("connection_state") == "ready" and entry["data"].get("mode") == "base":
                last_connected = entry["last_success_at"]
        except urllib.error.HTTPError as error:
            entry["error"] = "http_" + str(error.code)
        except FileNotFoundError:
            entry["error"] = "token_unavailable"
        except (TimeoutError, urllib.error.URLError, ConnectionError):
            entry["error"] = "unreachable"
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            entry["error"] = "invalid_response"
        endpoints[endpoint] = entry
    return {"version": 1, "checked_at": stamp(), "last_base_connected_at": last_connected, "endpoints": endpoints}


def event_names(response):
    """Only event names cross this boundary; raw event data is never published."""
    event = None
    while True:
        line = response.readline(65537)
        if not line:
            return
        if len(line) > 65536:
            raise ValueError("oversized event line")
        line = line.rstrip(b"\r\n")
        if not line:
            if event in ("button.updated", "connection.changed", "resync"):
                yield event
            event = None
        elif line.startswith(b"event:"):
            event = line[6:].strip().decode("ascii", errors="replace")


def watch_events(token_file, wake, stopped):
    while not stopped.is_set():
        try:
            with open_api("events", token_file, timeout=60) as response:
                if response.headers.get_content_type() != "text/event-stream":
                    raise ValueError("unexpected event response")
                print("LoRa event stream connected", flush=True)
                try:
                    wake.put_nowait("all")
                except queue.Full:
                    pass
                for event in event_names(response):
                    if stopped.is_set():
                        return
                    try:
                        wake.put_nowait("buttons" if event == "button.updated" else "all")
                    except queue.Full:
                        pass  # A queued refresh reads the latest complete snapshot.
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
            pass
        stopped.wait(2)


def write_snapshot(path, snapshot):
    path = Path(path)
    fd, temp = tempfile.mkstemp(prefix=".lora-status-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o640)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--token-file", default="/etc/kfbg-lora-api/local-api-token")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    snapshot = read_snapshot(args.snapshot)
    fetch = lambda endpoint: read_api(endpoint, args.token_file)
    if args.once:
        write_snapshot(args.snapshot, poll(snapshot, fetch))
        return
    wake, stopped = queue.Queue(maxsize=16), threading.Event()
    threading.Thread(target=watch_events, args=(args.token_file, wake, stopped), daemon=True).start()
    next_poll = 0
    try:
        while True:
            if time.monotonic() >= next_poll:
                snapshot = poll(snapshot, fetch)
                write_snapshot(args.snapshot, snapshot)
                next_poll = time.monotonic() + POLL_SECONDS
            try:
                signal = wake.get(timeout=max(.05, next_poll - time.monotonic()))
            except queue.Empty:
                continue
            while True:
                try:
                    if wake.get_nowait() == "all":
                        signal = "all"
                except queue.Empty:
                    break
            requested = ("status", "buttons", "sensors", "nodes") if signal == "all" else ("buttons",)
            snapshot = poll(snapshot, fetch, requested)
            write_snapshot(args.snapshot, snapshot)
    finally:
        stopped.set()


if __name__ == "__main__":
    main()
