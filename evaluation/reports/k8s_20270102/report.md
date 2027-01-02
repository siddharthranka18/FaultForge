# FaultForge Kubernetes reliability experiments

Each run used fresh HTTP connections to the target Service's /health/db endpoint from the other application Pod. The client aimed for two requests per second with a 1.5 s socket timeout. Only HTTP 200 responses with healthy JSON count as successes.

| Experiment | Target | Sent | OK | Failed | Success rate | Mean (ms) | p95 (ms) |
|---|---|---:|---:|---:|---:|---:|---:|
| replacement | orders | 56 | 15 | 41 | 26.79% | 137.05 | 942.86 |
| scale | payments | 27 | 24 | 3 | 88.89% | 142.88 | 496.58 |
| rollout | orders | 65 | 61 | 4 | 93.85% | 50.47 | 131.38 |

Latency covers successful requests only. The p95 is the nearest-rank 95th percentile. Success rates apply only to these short samples. They include the baseline and final checks.

## What clients saw

Each character is one attempt in start order. A dot means success, T means timeout, R means refused, X means reset, H means HTTP error and ? means another error.

```text
replacement  .......XRRRRRRRRRRRRRTTTTTTTTTTTTTTTTTTTTTTTTTTT........
scale        ......T...T...H............
rollout      ......................RR...........T................R............
```

See the [request trace](trace.csv) for individual timings. The client clock starts at zero for each run.

## Replacement

Run started at 2027-01-02T05:19:37.334592+00:00. The longest interval between request starts was 0.637 s.

Deleted the only Orders Pod (orders-b59d6f984-k9dn6). Kubernetes replaced it with orders-b59d6f984-lj75j. The runner observed a ready Pod and Service endpoint after 23.86 s from issuing the delete command.

Failures included 1 ConnectionResetError, 13 ConnectionRefusedError, 27 TimeoutError.

Observed failure intervals were 21.17 s.

## Scale

Run started at 2027-01-02T05:20:42.569022+00:00. The longest interval between request starts was 0.831 s.

Scaled Payments to two replicas. The successful requests counted in each Pod's access log were payments-6cbd5b46d4-6mhgj (9) and payments-6cbd5b46d4-vqrgn (15). Restored one replica (payments-6cbd5b46d4-vqrgn).

Failures included 2 TimeoutError, 1 http_503.

Observed failure intervals were 0.67 s, 0.57 s, 0.53 s.

## Rollout

Run started at 2027-01-02T05:22:24.950554+00:00. The longest interval between request starts was 1.791 s.

Changed the Orders processing timeout from 1 to 2 seconds and verified the new Pod's environment. Revision 3 became 4 in 13.41 s. Rollback restored the original Pod template as revision 5 in 14.98 s. Timings include client polling.

Failures included 3 ConnectionRefusedError, 1 TimeoutError.

Observed failure intervals were 1.00 s, 1.79 s, 0.50 s.

## Interpretation

Each interval runs from the start of a failed request to the start of the next successful request, grouping consecutive failures. Overlapping requests and sampling make these estimates approximate. Readiness observations also include kubectl overhead. These probes exercise HTTP and database connectivity. They do not measure checkout throughput or establish the cause of individual failures.
