"""Low-rate HTTP experiments for the single-node FaultForge lab (Python 3.12)."""

import argparse
import csv
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from math import ceil
from pathlib import Path
from statistics import mean
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "evaluation/reports/generated/k8s"
KUBE = ["kubectl", "--context=k3d-faultforge", "-n", "faultforge"]
REVISION = "deployment.kubernetes.io/revision"


def kubectl(*args):
    return subprocess.run(KUBE + list(args), check=True, stdout=subprocess.PIPE,
                          text=True, timeout=150).stdout.strip()


def get(*args):
    return json.loads(kubectl("get", *args, "-o", "json"))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def ready_pods(app, count):
    """Exclude terminating Pods and wait for both Pod and Service readiness."""
    until = time.monotonic() + 90
    while time.monotonic() < until:
        pods = get("pods", "-l", "app=" + app)["items"]
        ready = {p["metadata"]["name"]: p for p in pods
                 if not p["metadata"].get("deletionTimestamp")
                 and any(c["type"] == "Ready" and c["status"] == "True"
                         for c in p["status"].get("conditions", []))}
        if len(ready) == len(pods) == count:
            slices = get("endpointslices", "-l", "kubernetes.io/service-name=" + app)["items"]
            targets = {ep["targetRef"]["name"] for s in slices for ep in s.get("endpoints", [])
                       if ep["conditions"].get("ready")}
            if set(ready) == targets:
                return ready
        time.sleep(1)
    raise RuntimeError(f"Expected {count} ready {app} Pods and Service endpoints")


def preflight():
    context = subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip()
    check(context == "k3d-faultforge", "Select the k3d-faultforge lab first")
    node = get("node", "k3d-faultforge-server-0")
    state = {c["type"]: c["status"] for c in node["status"]["conditions"]}
    check(state["Ready"] == "True" and state["MemoryPressure"] == state["DiskPressure"] == "False",
          "Node is unhealthy or under pressure")
    for app in ("orders", "payments"):
        deployment = get("deployment", app)
        check(deployment["spec"]["replicas"] == deployment["status"].get("readyReplicas") == 1,
              f"Start with one ready {app} replica")


@contextmanager
def traffic(target, data):
    """Run the client in the other Deployment so Pod replacement cannot kill it."""
    source = "payments" if target == "orders" else "orders"
    marker = uuid.uuid4().hex
    client = Path(__file__).with_name("probe.py").read_text(encoding="utf-8")
    cmd = KUBE + ["exec", "-i", "deployment/" + source, "-c", source, "--",
                  "python", "-u", "-c", client, target, marker]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        try:
            check(proc.stdout.readline().strip() == "ready", "Four healthy baseline probes required")
            yield marker
            time.sleep(3)
        finally:
            try:
                output, _ = proc.communicate("stop\n", timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        check(proc.returncode == 0, "In-cluster probe failed")
        rows = json.loads(output)
        check(len(rows) >= 8 and all(row["status"] == "ok" for row in rows[-3:]),
              "No stable recovery at the end of the sample")
        data["target"] = target
        data["samples"] = rows


def replacement(data):
    old, = ready_pods("orders", 1)
    with traffic("orders", data):
        start = time.monotonic()
        kubectl("delete", "pod", old, "--wait=false")
        # A delete request can return before the old endpoint disappears.
        kubectl("wait", "--for=delete", "pod/" + old, "--timeout=90s")
        pods = ready_pods("orders", 1)
        data["ready_observed_s"] = round(time.monotonic() - start, 3)
        new, = pods
        check(old != new, "Expected a different Orders Pod")
        data.update(before=old, after=new)


def scale_payments(data):
    original, = ready_pods("payments", 1)
    kubectl("scale", "deployment/payments", "--current-replicas=1", "--replicas=2")
    try:
        pair = ready_pods("payments", 2)
        check(original in pair, "Expected the original Payments Pod")
        with traffic("payments", data) as marker:
            time.sleep(9)
        counts = {}
        for pod in pair:
            logs = kubectl("logs", pod, "-c", "payments", "--tail=250")
            counts[pod] = sum(f"experiment={marker} " in line and " 200 " in line
                              for line in logs.splitlines())
        check(all(counts.values()), f"Expected traffic on both Pods: {counts}")
        check(sum(counts.values()) == sum(r["status"] == "ok" for r in data["samples"]),
              f"Service responses and successful access log counts differ: {counts}")
        data["served_by"] = counts
    finally:
        kubectl("scale", "deployment/payments", "--current-replicas=2", "--replicas=1")
        remaining, = ready_pods("payments", 1)
        data["remaining"] = remaining


def rolling_update(data):
    deployment = get("deployment", "orders")
    check(deployment["spec"]["strategy"]["type"] == "RollingUpdate", "Expected rolling updates")
    original = deployment["spec"]["template"]
    revision = deployment["metadata"]["annotations"][REVISION]
    setting = "ORDER_PROCESSING_TIMEOUT_SECONDS"
    env = original["spec"]["containers"][0].get("env", [])
    check(all(e["name"] != setting for e in env), "Expected the default Orders timeout")
    old, = ready_pods("orders", 1)
    data.update(before=old, original_revision=revision)
    with traffic("orders", data):
        start = time.monotonic()
        try:
            kubectl("set", "env", "deployment/orders", f"{setting}=2")
            kubectl("rollout", "status", "deployment/orders", "--timeout=120s")
            updated, = ready_pods("orders", 1)
            data["update_observed_s"] = round(time.monotonic() - start, 3)
            check(updated != old, "No new Pod on rollout")
            value = kubectl("exec", updated, "--", "python", "-c",
                            f"import os; print(os.environ.get('{setting}'))")
            check(value == "2", "Updated Pod did not receive the timeout")
            current = get("deployment", "orders")
            data.update(updated=updated, updated_revision=current["metadata"]["annotations"][REVISION])
        finally:
            # Restore the exact starting revision even if rollout verification failed.
            rollback = time.monotonic()
            kubectl("rollout", "undo", "deployment/orders", f"--to-revision={revision}")
            kubectl("rollout", "status", "deployment/orders", "--timeout=120s")
            restored, = ready_pods("orders", 1)
            data["rollback_observed_s"] = round(time.monotonic() - rollback, 3)
            final = get("deployment", "orders")
            check(final["spec"]["template"] == original, "Original Pod template was not restored")
            data.update(restored=restored, restored_revision=final["metadata"]["annotations"][REVISION])


def stats(rows):
    counts = Counter(r["status"] for r in rows)
    times = sorted(r["ms"] for r in rows if r["status"] == "ok")
    check(times, "No successful samples")
    failed = [i for i, row in enumerate(rows) if row["status"] != "ok"]
    gaps = []
    for i in failed:
        if i and rows[i - 1]["status"] != "ok":
            continue
        recovered = next((r for r in rows[i + 1:] if r["status"] == "ok"), None)
        check(recovered is not None, "Unrecovered failure")
        gaps.append(round(recovered["start_s"] - rows[i]["start_s"], 3))
    return dict(requests=len(rows), success=len(times), failed=len(failed), outcomes=dict(counts),
                availability_pct=round(100 * len(times) / len(rows), 2),
                mean_ms=round(mean(times), 2), p95_ms=times[ceil(.95 * len(times)) - 1],
                observed_gaps_s=gaps)


def run(name, experiment):
    preflight()
    data = {"experiment": name, "started_utc": datetime.now(timezone.utc).isoformat()}
    experiment(data)
    data["stats"] = stats(data["samples"])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in data.items() if k != "samples"}, indent=2))


def report():
    """Recompute metrics offline from the three saved runs and export a request trace."""
    runs = {}
    for name in ("replacement", "scale", "rollout"):
        data = json.loads((OUTPUT / f"{name}.json").read_text(encoding="utf-8"))
        check(data["experiment"] == name, "Mismatched experiment file")
        data["stats"] = stats(data["samples"])
        runs[name] = data
    lines = [
        "# FaultForge Kubernetes reliability experiments",
        "",
        "Each run used fresh HTTP connections to the target Service's /health/db endpoint "
        "from the other application Pod. The client aimed for two requests per second "
        "with a 1.5 s socket timeout. Only HTTP 200 responses with healthy JSON count as successes.",
        "",
        "| Experiment | Target | Sent | OK | Failed | Success rate | Mean (ms) | p95 (ms) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, data in runs.items():
        s = data["stats"]
        lines.append(f"| {name} | {data['target']} | {s['requests']} | {s['success']} | "
                     f"{s['failed']} | {s['availability_pct']:.2f}% | {s['mean_ms']:.2f} | {s['p95_ms']:.2f} |")
    lines.extend([
        "",
        "Latency covers successful requests only. The p95 is the nearest-rank 95th percentile. "
        "Success rates apply only to these short samples. They include the baseline and final checks.",
        "",
        "## What clients saw",
        "",
        "Each character is one attempt in start order. A dot means success, T means timeout, "
        "R means refused, X means reset, H means HTTP error and ? means another error.",
        "",
        "```text",
    ])
    symbols = {"ok": ".", "TimeoutError": "T", "ConnectionRefusedError": "R", "ConnectionResetError": "X"}
    with (OUTPUT / "trace.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["experiment", "target", "request", "relative_start_s", "duration_ms", "outcome"])
        for name, data in runs.items():
            track = ""
            for i, row in enumerate(data["samples"], 1):
                status = row["status"]
                track += symbols.get(status, "H" if status.startswith("http_") else "?")
                writer.writerow([name, data["target"], i, row["start_s"], row["ms"], status])
            lines.append(f"{name:12} {track}")
    lines.extend(["```", "", "See the [request trace](trace.csv) for individual timings. "
                  "The client clock starts at zero for each run."])
    for name, data in runs.items():
        s = data["stats"]
        rows = data["samples"]
        spacing = max(b["start_s"] - a["start_s"] for a, b in zip(rows, rows[1:]))
        lines.extend(["", f"## {name.capitalize()}", "", f"Run started at {data['started_utc']}. "
                      f"The longest interval between request starts was {spacing:.3f} s.", ""])
        if name == "replacement":
            lines.append(f"Deleted the only Orders Pod ({data['before']}). Kubernetes replaced it "
                         f"with {data['after']}. The runner observed a ready Pod and Service endpoint "
                         f"after {data['ready_observed_s']:.2f} s from issuing the delete command.")
        elif name == "scale":
            lines.append("Scaled Payments to two replicas. The successful requests counted in each Pod's "
                         "access log were " + " and ".join(f"{p} ({n})" for p, n in data["served_by"].items())
                         + f". Restored one replica ({data['remaining']}).")
        else:
            lines.append(f"Changed the Orders processing timeout from 1 to 2 seconds and verified the "
                         f"new Pod's environment. Revision {data['original_revision']} became "
                         f"{data['updated_revision']} in {data['update_observed_s']:.2f} s. "
                         f"Rollback restored the original Pod template as revision {data['restored_revision']} "
                         f"in {data['rollback_observed_s']:.2f} s. Timings include client polling.")
        errors = [f"{count} {key}" for key, count in s["outcomes"].items() if key != "ok"]
        if errors:
            lines.extend(["", "Failures included " + ", ".join(errors) + "."])
            intervals = ", ".join(f"{v:.2f} s" for v in s["observed_gaps_s"])
            lines.extend(["", f"Observed failure intervals were {intervals}."])
    lines.extend(["", "## Interpretation", "",
                  "Each interval runs from the start of a failed request to the start of the next "
                  "successful request, grouping consecutive failures. Overlapping requests and sampling "
                  "make these estimates approximate. Readiness observations also include kubectl overhead. "
                  "These probes exercise HTTP and database connectivity. They do not measure checkout "
                  "throughput or establish the cause of individual failures."])
    path = OUTPUT / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    experiments = {"replacement": replacement, "scale": scale_payments, "rollout": rolling_update}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=[*experiments, "report"])
    name = parser.parse_args().experiment
    if name == "report":
        report()
    else:
        run(name, experiments[name])
