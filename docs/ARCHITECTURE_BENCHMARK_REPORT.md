# Architecture benchmark report

Results reflect only files available to this process. Missing stages are not inferred.
Metrics are synthetic lab measurements, not production capacity or security guarantees.

## Stage snapshots

| Stage | Timestamp | Top combination | E2E correlation % | P95 ms |
| --- | --- | --- | ---: | ---: |
| v0.12.02 | 2026-12-08T18:56:17.132177+00:00 | hybrid_log_views+w3c_full_otel | 100.0 | 223.57 |
| v0.12.02 | 2026-12-08T19:11:21.301647+00:00 | hybrid_log_views+w3c_full_otel | 100.0 | 360.56 |
| v0.12.02 | 2026-12-08T20:44:09.353135+00:00 | hybrid_log_views+w3c_full_otel | 100.0 | 500.76 |

## Latest soak campaign

Profile: steady_enterprise; started: 2026-12-08T20:32:57.234270+00:00.

| Window | Requests | P95 ms | Correlation % | Blocked | 429 | 507 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 3 | 524.08 | 100.0 | 1 | 0 | 0 |
| 1 | 3 | 10002.7 | 100.0 | 1 | 0 | 0 |
| 2 | 3 | 473.31 | 100.0 | 1 | 0 | 0 |
| 3 | 3 | 431.8 | 100.0 | 1 | 0 | 0 |
| 4 | 3 | 645.56 | 100.0 | 1 | 0 | 0 |
| 5 | 3 | 250.57 | 100.0 | 1 | 0 | 0 |
| 6 | 3 | 311.36 | 100.0 | 1 | 0 | 0 |
| 7 | 3 | 615.85 | 100.0 | 1 | 0 | 0 |
| 8 | 3 | 494.16 | 100.0 | 1 | 0 | 0 |
| 9 | 3 | 339.23 | 100.0 | 1 | 0 | 0 |
| 10 | 3 | 416.49 | 100.0 | 1 | 0 | 0 |
| 11 | 3 | 5194.7 | 100.0 | 1 | 0 | 0 |
| 12 | 3 | 357.64 | 100.0 | 1 | 0 | 0 |
| 13 | 3 | 312.9 | 100.0 | 1 | 0 | 0 |
| 14 | 3 | 268.11 | 100.0 | 1 | 0 | 0 |
| 15 | 3 | 548.82 | 100.0 | 1 | 0 | 0 |
| 16 | 3 | 459.13 | 100.0 | 1 | 0 | 0 |
| 17 | 3 | 5103.82 | 100.0 | 1 | 0 | 0 |
| 18 | 3 | 281.89 | 100.0 | 1 | 0 | 0 |
| 19 | 3 | 461.23 | 100.0 | 1 | 0 | 0 |
| 20 | 3 | 436.6 | 100.0 | 1 | 0 | 0 |
| 21 | 3 | 5074.76 | 100.0 | 1 | 0 | 0 |
| 22 | 3 | 434.55 | 100.0 | 1 | 0 | 0 |
| 23 | 3 | 5225.81 | 100.0 | 1 | 0 | 0 |
| 24 | 3 | 517.78 | 100.0 | 1 | 0 | 0 |
| 25 | 3 | 5195.44 | 100.0 | 1 | 0 | 0 |
| 26 | 3 | 314.96 | 100.0 | 1 | 0 | 0 |
| 27 | 3 | 481.83 | 100.0 | 1 | 0 | 0 |
| 28 | 3 | 520.51 | 100.0 | 1 | 0 | 0 |
| 29 | 3 | 312.0 | 100.0 | 1 | 0 | 0 |
| 30 | 3 | 295.65 | 100.0 | 1 | 0 | 0 |
| 31 | 3 | 5340.14 | 100.0 | 1 | 0 | 0 |
| 32 | 3 | 581.07 | 100.0 | 1 | 0 | 0 |
| 33 | 3 | 399.12 | 100.0 | 1 | 0 | 0 |
| 34 | 3 | 248.26 | 100.0 | 1 | 0 | 0 |
| 35 | 3 | 359.65 | 100.0 | 1 | 0 | 0 |
| 36 | 3 | 451.8 | 100.0 | 1 | 0 | 0 |
| 37 | 3 | 5088.12 | 100.0 | 1 | 0 | 0 |
| 38 | 3 | 369.86 | 100.0 | 1 | 0 | 0 |
| 39 | 3 | 5296.19 | 100.0 | 1 | 0 | 0 |

## Trend Analysis & Soak Campaign Findings

- Peak P95: 10002.7 ms (window 1).
- Model Armor blocked 40/120 requests (33.33% of all requests, not attack detection rate).
- W3C correlation (HTTP 200 only): baseline 100.00%; minimum 100.00% at window 0.
- No correlation drop between measured windows observed.
- BigQuery flush results by window (reported rows include events; they do not prove rows were inserted):

  | Window | bigquery_flush_status | Rows processed | Rows buffered | Events dropped |
  | ---: | --- | ---: | ---: | --- |
  | 0 | buffered_fallback | 10 | 10 | False |
  | 1 | buffered_fallback | 10 | 10 | False |
  | 2 | buffered_fallback | 10 | 10 | False |
  | 3 | buffered_fallback | 10 | 10 | False |
  | 4 | buffered_fallback | 10 | 10 | False |
  | 5 | buffered_fallback | 10 | 10 | False |
  | 6 | buffered_fallback | 10 | 10 | False |
  | 7 | buffered_fallback | 10 | 10 | False |
  | 8 | buffered_fallback | 10 | 10 | False |
  | 9 | buffered_fallback | 10 | 10 | False |
  | 10 | buffered_fallback | 10 | 10 | False |
  | 11 | buffered_fallback | 10 | 10 | False |
  | 12 | buffered_fallback | 10 | 10 | False |
  | 13 | buffered_fallback | 10 | 10 | False |
  | 14 | buffered_fallback | 10 | 10 | False |
  | 15 | buffered_fallback | 10 | 10 | False |
  | 16 | buffered_fallback | 10 | 10 | False |
  | 17 | buffered_fallback | 10 | 10 | False |
  | 18 | buffered_fallback | 10 | 10 | False |
  | 19 | buffered_fallback | 10 | 10 | False |
  | 20 | buffered_fallback | 10 | 10 | False |
  | 21 | buffered_fallback | 10 | 10 | False |
  | 22 | buffered_fallback | 10 | 10 | False |
  | 23 | buffered_fallback | 10 | 10 | False |
  | 24 | buffered_fallback | 10 | 10 | False |
  | 25 | buffered_fallback | 10 | 10 | False |
  | 26 | buffered_fallback | 10 | 10 | False |
  | 27 | buffered_fallback | 10 | 10 | False |
  | 28 | buffered_fallback | 10 | 10 | False |
  | 29 | buffered_fallback | 10 | 10 | False |
  | 30 | buffered_fallback | 10 | 10 | False |
  | 31 | buffered_fallback | 10 | 10 | False |
  | 32 | buffered_fallback | 10 | 10 | False |
  | 33 | buffered_fallback | 10 | 10 | False |
  | 34 | buffered_fallback | 10 | 10 | False |
  | 35 | buffered_fallback | 10 | 10 | False |
  | 36 | buffered_fallback | 10 | 10 | False |
  | 37 | buffered_fallback | 10 | 10 | False |
  | 38 | buffered_fallback | 10 | 10 | False |
  | 39 | buffered_fallback | 10 | 10 | False |

## Production Readiness Checklist (Sandbox vs. Enterprise GCP)

No live validation in `t-mobile-geap-sbox` is established by this report. Check deployment-specific evidence before marking any item complete.

| Capability | Sandbox / lab evidence | Enterprise GCP next steps |
| --- | --- | --- |
| Sidecar W3C | Separate local HTTP agent/MCP processes tested; Cloud Run sidecar not verified here. | Validate end-to-end propagation, service identity and isolation in the deployed environment. |
| Hybrid Log Views | Lab strategy and logical views tested locally; no proof of live IAM isolation. | Configure and verify real log access controls, retention and monitoring. |
| Model Armor Guardrails | Deterministic local simulation; not managed Google Cloud Model Armor or a mandatory perimeter. | Evaluate managed Model Armor, enforced routing, policies and access controls. |
| DLP redaction | Pattern-based lab masking tested locally; not a comprehensive managed DLP guarantee. | Evaluate managed Sensitive Data Protection and validate policies against real data classifications. |
| BigQuery fallback | Local file fallback and mocked insert tests; live sandbox streaming/fallback not verified here. | Grant least-privilege IAM, validate direct streaming, deduplication and durable replay. |
| Cloud Trace / Monitoring | Direct exporters are disabled in the sandbox configuration. | Enable and validate native Cloud Trace gRPC and custom Monitoring descriptors with required permissions. |
| VPC Service Controls | Not configured or validated by this lab. | Design and test service perimeters and supported integrations before enforcement. |

## BigQuery

```sql
SELECT recorded_at, profile, window_index, p95_ms, correlation_rate_pct, blocked, errors_429, errors_507 FROM `t-mobile-geap-sbox.telemetry_lab.simulation_traces` WHERE event_type = 'soak_window' ORDER BY recorded_at DESC;
```

## Cloud Log Analytics

Replace `PROJECT_ID` with the project containing the `_Default` log bucket.

```sql
SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team, JSON_VALUE(json_payload.verdict) AS verdict FROM `PROJECT_ID.global._Default._AllLogs` WHERE JSON_VALUE(json_payload.event_type) = 'model_armor_decision' ORDER BY timestamp DESC LIMIT 100;
```
