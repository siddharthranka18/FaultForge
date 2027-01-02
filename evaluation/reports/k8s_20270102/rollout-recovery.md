# Orders rollout investigation

The original Orders update and rollback dropped four of 65 requests. An unchanged control reproduced two TCP refusals. After adding a readiness hold and a shutdown delay, **173 of 173 probes succeeded across two update and rollback cycles**. This result covers the sampled requests on one local node.

## Comparison

| Run | Success | Failed | Success rate | Mean | p95 | Update | Rollback |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original | 61/65 | 4 | 93.85% | 50.47 ms | 131.38 ms | 13.41 s | 14.98 s |
| Unchanged control | 178/180 | 2 | 98.89% | 103.96 ms | 451.31 ms | 73.50 s | 11.88 s |
| Fixed | 84/84 | 0 | 100% | 34.36 ms | 58.09 ms | 16.67 s | 19.27 s |
| Fixed repeat | 89/89 | 0 | 100% | 26.41 ms | 52.01 ms | 19.88 s | 19.50 s |

[Original request trace](trace.csv) · [Control and fixed traces](rollout-reruns.csv) · [Runner](../../infrastructure/k8s/rollout_trace.py)

All runs targeted `http://orders:8001/health/db` from the Payments Pod using fresh connections, approximately two attempts per second and a 1.5-second socket timeout. There were no retries. Each run changed the Orders processing timeout from one to two seconds, verified the updated Pod and restored the original template. The processing timeout applies to order creation. It does not change the health probe's socket timeout.

Latency covers successful requests only. The p95 uses nearest rank. Sample counts vary with rollout duration and host load. Durations include kubectl polling and waiting for terminating Pods. The slower control illustrates why a single run cannot isolate latency changes caused by the fix.

## Evidence from the four failures

| Request | Start in original sample | Result | Interpretation |
|---|---:|---|---|
| 23 | 11.032 s | Refused in 1.76 ms | TCP connection refused near the forward handoff |
| 24 | 11.532 s | Refused in 1.54 ms | Second refusal, then request 25 succeeded |
| 36 | 18.553 s | Timeout after 1,776 ms | The next attempt started 1.791 s later, well beyond the 0.5 s target interval |
| 53 | 28.358 s | Refused in 1.64 ms | Single refusal between successful requests near rollback |

**Likely cause of the refusals.** The old configuration could retire the outgoing Pod as soon as its replacement first passed readiness. It allowed the server to stop accepting connections immediately while routing changes were propagating. The old Deployment already effectively allowed one extra Pod and zero unavailable Pods at this replica count. Making those limits explicit alone would not address the timing gap.

The control captured Uvicorn starting shutdown at 06:55:34.648 UTC. One request was refused at 06:55:35.061 UTC, 413 ms later. The second refusal occurred at 06:56:20.058 UTC during rollback. The original per-request destination addresses were not captured, and the control endpoint watcher only returned its initial state. These observations support a shutdown race but cannot identify the exact destination of each refusal.

**Timeout remains unresolved.** The long gap between starts is consistent with a scheduling stall. The original trace cannot separate node load, client scheduling, network delays and server or database latency. The timeout did not recur in the unchanged control or either fixed run. The evidence does not establish that shutdown handling fixed that particular request.

## What changed

The [Orders Deployment](../../infrastructure/k8s/orders.yaml) now waits for five seconds of continuous readiness before retiring the old Pod. A five-second native `preStop` sleep gives Service routing time to converge before Kubernetes sends SIGTERM to Uvicorn. This uses part of the existing 30-second termination grace period. The old and new Pods overlap temporarily. The image, steady replica count and client timeout stay the same.

| Forward handoff, UTC | Replacement observed ready | Old endpoint marked terminating | Uvicorn began shutdown |
|---|---|---|---|
| Fixed | 06:57:41.170 | 06:57:46.079 | 06:57:51.267 |
| Fixed repeat | 06:58:45.458 | 06:58:50.285 | 06:58:55.103 |

The endpoint watcher records when the Windows client observes each change. Server shutdown comes from timestamped container logs. The roughly five-second separation includes watch latency and clock differences. All observed fixed-run endpoint states had at least one ready backend. Both rollbacks restored the starting Pod template. These measurements cover database health checks, not checkout throughput, abrupt crashes or node failure.

For Kubernetes behaviour, see [Deployment minimum readiness](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#min-ready-seconds) and [container lifecycle hooks](https://kubernetes.io/docs/concepts/containers/container-lifecycle-hooks/).
