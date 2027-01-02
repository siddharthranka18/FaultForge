"""Executed inside the client Pod by experiments.py using the standard library only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def sample(url, start):
    sent = time.monotonic()
    utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    stage = "open"
    try:
        with urlopen(url, timeout=1.5) as response:
            stage = "body"
            status = "ok" if response.status == 200 and json.load(response)["status"] == "ok" else "bad_body"
    except HTTPError as exc:
        status = f"http_{exc.code}"
    except URLError as exc:
        status = type(exc.reason).__name__
        stage = "url_error"
    except (OSError, ValueError, KeyError) as exc:
        status = type(exc).__name__
    row = {"start_s": round(sent - start, 4), "ms": round((time.monotonic() - sent) * 1000, 2),
           "status": status, "sent_utc": utc}
    if status != "ok":
        row["error_stage"] = stage
    return row


def main(target, marker):
    port = {"orders": 8001, "payments": 8002}[target]
    url = f"http://{target}:{port}/health/db?experiment={marker}"
    stop = threading.Event()

    def listen():
        os.read(0, 128)  # Stop on a host signal or when the caller disconnects.
        stop.set()

    threading.Thread(target=listen, daemon=True).start()
    start = time.monotonic()
    futures = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        # Independent connections. A slow response must not stop the next sample.
        while not stop.is_set() and time.monotonic() - start < 300:
            sent = time.monotonic()
            futures.append(pool.submit(sample, url, start))
            if len(futures) == 4:
                if any(f.result()["status"] != "ok" for f in futures):
                    raise RuntimeError("Unhealthy baseline")
                print("ready", flush=True)
            stop.wait(max(0, sent + 0.5 - time.monotonic()))
    if not stop.is_set():
        raise TimeoutError("Experiment exceeded five minutes")
    print(json.dumps([f.result() for f in futures]))


if __name__ == "__main__":
    main(*sys.argv[1:])
