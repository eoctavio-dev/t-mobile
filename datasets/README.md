# Datasets

Generados por `make benchmark-matrix` (ignorados por git salvo este archivo).

- `requests_dataset.csv` / `.jsonl`: una fila por petición (`run_id`, `combination_id`,
  `logging_strategy`, `otel_strategy`, `agent_id`, `team_id`, `selected_tool`,
  `http_status`, `latency_ms`, `mcp_had_spike`, `trace_propagated`,
  `structured_log_intact`, `pii_leaked`).
- `summary_dataset.csv`: una fila por corrida y combinación (`requests`,
  `success_rate_pct`, `error_429_pct`, `error_507_pct`, `e2e_correlation_pct`,
  `pii_leak_pct`, `p50_ms`, `p95_ms`, `p99_ms`).

Ejemplo de análisis: `pandas.read_csv("datasets/summary_dataset.csv").groupby("combination_id").mean(numeric_only=True)`.

- `scaling_dataset.csv` (`make benchmark-scaling`): una fila por combinación,
  número de agentes y concurrencia (`agents`, `concurrency`, `requests`,
  `success_rate_pct`, `error_429_pct`, `error_507_pct`, `e2e_correlation_pct`,
  `pii_leak_pct`, `p50_ms`, `p95_ms`, `p99_ms`). Las cuotas usadas son supuestos.
