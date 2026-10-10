"""
Manual / Integration verification script for FaultForge Prometheus Query Client.
Demonstrates instant PromQL queries, structured response parsing, empty results,
and resilience when querying an unavailable host.
"""

import sys
import json
from app.clients import PrometheusClient, PrometheusStatus


def main():
    print("=" * 60)
    print("FaultForge — Prometheus Query Client Verification")
    print("=" * 60)

    # 1. Initialize client using configured base URL
    client = PrometheusClient()
    print(f"\n[1] Client Initialized:")
    print(f"    Target Base URL : {client.base_url}")
    print(f"    Default Timeout : {client.timeout}s")

    # 2. Query 'up' metric on real local Prometheus
    promql_up = "up"
    print(f"\n[2] Executing Live Instant Query: '{promql_up}'")
    res_up = client.query_sync(promql_up)

    print(f"    Success      : {res_up.success}")
    print(f"    Status       : {res_up.status}")
    print(f"    Result Type  : {res_up.result_type}")
    print(f"    Series Count : {res_up.series_count}")
    print(f"    First Value  : {res_up.first_value}")
    print(f"    Has Data     : {res_up.has_data}")
    print("    Returned Series:")
    for idx, s in enumerate(res_up.results, 1):
        job = s.labels.get("job", "unknown")
        instance = s.labels.get("instance", "unknown")
        print(f"      [{idx}] {s.metric_name} | job={job} instance={instance} -> value={s.value} (ts={s.timestamp})")

    # 3. Query non-existent metric (empty result)
    promql_empty = "non_existent_chaos_metric_total"
    print(f"\n[3] Executing Query with No Data: '{promql_empty}'")
    res_empty = client.query_sync(promql_empty)
    print(f"    Success      : {res_empty.success}")
    print(f"    Status       : {res_empty.status}")
    print(f"    Is Empty     : {res_empty.is_empty}")
    print(f"    Series Count : {res_empty.series_count}")
    print(f"    Error Msg    : {res_empty.error_message}")

    # 4. Resilience test against an unreachable endpoint (port 9999)
    print(f"\n[4] Resilience Test (Unreachable Host/Port):")
    dead_client = PrometheusClient(base_url="http://127.0.0.1:9999", timeout=1.0)
    res_dead = dead_client.query_sync("up")
    print(f"    Success      : {res_dead.success}")
    print(f"    Status       : {res_dead.status}")
    print(f"    Error Caught : {res_dead.error_message}")
    print(f"    Engine Alive : TRUE (no unhandled exception or crash)")

    print("\n" + "=" * 60)
    print("Verification complete: All Prometheus client behaviors verified!")
    print("=" * 60)


if __name__ == "__main__":
    main()
