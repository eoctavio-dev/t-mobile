# Architecture benchmark report

Results reflect only files available to this process. Missing stages are not inferred.
Metrics are synthetic lab measurements, not production capacity or security guarantees.

## Stage snapshots

| Stage | Timestamp | Top combination | E2E correlation % | P95 ms |
| --- | --- | --- | ---: | ---: |
| v0.12.01 | 2026-12-08T02:58:47.806207+00:00 | hybrid_log_views+w3c_full_otel | 100.0 | 207.1 |

## Latest soak campaign

Profile: otel_drift_incident; started: 2026-12-08T02:55:43.232868+00:00.

| Window | Requests | P95 ms | Correlation % | Blocked | 429 | 507 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 8 | 499.03 | 100.0 | 1 | 0 | 0 |
| 1 | 8 | 365.89 | 100.0 | 1 | 0 | 0 |
| 2 | 8 | 399.58 | 0.0 | 1 | 0 | 0 |
| 3 | 8 | 422.66 | 0.0 | 1 | 0 | 0 |
| 4 | 8 | 557.28 | 0.0 | 1 | 0 | 0 |
| 5 | 8 | 489.74 | 0.0 | 1 | 0 | 0 |
| 6 | 8 | 569.31 | 100.0 | 1 | 0 | 0 |
| 7 | 8 | 626.53 | 100.0 | 1 | 0 | 0 |

## Trend Analysis & Soak Campaign Findings

- Peak P95: 626.53 ms (window 7).
- Model Armor blocked 8/64 requests (12.50% of all requests, not attack detection rate).
- W3C correlation (HTTP 200 only): baseline 100.00%; minimum 0.00% at window 2.
- Correlation dropped from 100.00% at window 1 to 0.00% at window 2.
- After the drop, correlation rose to 100.00% at window 6; pre-drop level restoration observed.
- BigQuery flush results by window (reported rows include events; they do not prove rows were inserted):

  | Window | bigquery_flush_status | Rows processed | Rows buffered | Events dropped |
  | ---: | --- | ---: | ---: | --- |
  | 0 | buffered_fallback | 52 | 52 | False |
  | 1 | buffered_fallback | 30 | 30 | False |
  | 2 | buffered_fallback | 23 | 23 | False |
  | 3 | buffered_fallback | 30 | 30 | False |
  | 4 | buffered_fallback | 23 | 23 | False |
  | 5 | buffered_fallback | 30 | 30 | False |
  | 6 | buffered_fallback | 30 | 30 | False |
  | 7 | buffered_fallback | 30 | 30 | False |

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
