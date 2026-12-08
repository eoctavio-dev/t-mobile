# Architecture benchmark report

Results reflect only files available to this process. Missing stages are not inferred.
Metrics are synthetic lab measurements, not production capacity or security guarantees.

## Stage snapshots

| Stage | Timestamp | Top combination | E2E correlation % | P95 ms |
| --- | --- | --- | ---: | ---: |
| No snapshots available | — | — | — | — |

## Latest soak campaign

Profile: otel_drift_incident; started: 2026-12-08T02:32:28.955456+00:00.

| Window | Requests | P95 ms | Correlation % | Blocked | 429 | 507 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 8 | 615.95 | 100.0 | 1 | 0 | 0 |
| 1 | 8 | 577.02 | 100.0 | 1 | 0 | 0 |
| 2 | 8 | 401.46 | 0.0 | 1 | 0 | 0 |
| 3 | 8 | 508.55 | 0.0 | 1 | 0 | 0 |
| 4 | 8 | 383.54 | 100.0 | 1 | 0 | 0 |
| 5 | 8 | 483.34 | 100.0 | 1 | 0 | 0 |

## BigQuery

```sql
SELECT recorded_at, profile, window_index, p95_ms, correlation_rate_pct, blocked, errors_429, errors_507 FROM `t-mobile-geap-sbox.telemetry_lab.simulation_traces` WHERE event_type = 'soak_window' ORDER BY recorded_at DESC;
```

## Cloud Log Analytics

Replace `PROJECT_ID` with the project containing the `_Default` log bucket.

```sql
SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team, JSON_VALUE(json_payload.verdict) AS verdict FROM `PROJECT_ID.global._Default._AllLogs` WHERE JSON_VALUE(json_payload.event_type) = 'model_armor_decision' ORDER BY timestamp DESC LIMIT 100;
```
