"""Replay the Orders experiment with endpoint and shutdown timing on the local lab."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import subprocess
from threading import Thread

import experiments as lab


@contextmanager
def watch(path, *args, lifecycle=False):
    """Keep only routing state or lifecycle messages, never application request bodies."""
    def consume(stream):
        with path.open("w", encoding="utf-8") as log:
            for line in stream:
                if lifecycle:
                    if not any(s in line for s in ("Shutting down", "Finished server process",
                                                  "Application shutdown complete")):
                        continue
                else:
                    observed = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    event = json.loads(line)
                    endpoints = event["object"].get("endpoints", [])
                    state = " ".join(
                        f"{ep['targetRef']['name']}={ep['conditions'].get('ready')}/"
                        f"{ep['conditions'].get('terminating')}" for ep in endpoints
                    )
                    line = f"{observed} {state}\n"
                log.write(line)
                log.flush()

    with subprocess.Popen(lab.KUBE + list(args), stdout=subprocess.PIPE, text=True) as proc:
        reader = Thread(target=consume, args=(proc.stdout,))
        reader.start()
        try:
            yield
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
            reader.join(timeout=5)


def traced_rollout(data):
    old, = lab.ready_pods("orders", 1)
    slices = lab.get("endpointslices", "-l", "kubernetes.io/service-name=orders")["items"]
    lab.check(len(slices) == 1, "Expected a single Orders EndpointSlice")
    url = ("/apis/discovery.k8s.io/v1/namespaces/faultforge/endpointslices"
           "?watch=true&resourceVersion=0&labelSelector=kubernetes.io%2Fservice-name%3Dorders")
    with watch(lab.OUTPUT / "endpoints.log", "get", "--raw", url), \
            watch(lab.OUTPUT / "shutdown.log", "logs", "-f", old, "--timestamps", "--tail=0", lifecycle=True):
        lab.rolling_update(data)


def check_trace(directory, label):
    data = json.loads((directory / "rollout.json").read_text(encoding="utf-8"))
    endpoints = (directory / "endpoints.log").read_text(encoding="utf-8")
    shutdown = (directory / "shutdown.log").read_text(encoding="utf-8")
    print(endpoints, shutdown, sep="\n")
    for row in data["samples"]:
        if row["status"] != "ok":
            print(row)
    if label == "control":
        return
    # A successful Kubernetes rollout alone cannot detect client-visible downtime.
    lab.check(not data["stats"]["failed"], "Client failures during the rollout")
    lab.check("Shutting down" in shutdown, "Missing outgoing server shutdown log")
    for key in ("before", "updated", "restored"):
        lab.check(f"{data[key]}=True/False" in endpoints, f"Missing ready endpoint for {key}")
    lab.check(all("=True/False" in line for line in endpoints.splitlines()),
              "Observed a routing state without a ready Orders endpoint")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("label", choices=("control", "fixed", "repeat"))
    label = parser.parse_args().label
    lab.OUTPUT = lab.OUTPUT / label
    lab.OUTPUT.mkdir(parents=True, exist_ok=True)
    lab.run("rollout", traced_rollout)
    check_trace(lab.OUTPUT, label)
