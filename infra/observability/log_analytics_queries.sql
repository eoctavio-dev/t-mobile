-- Replace PROJECT_ID and LOCATION with the project and _Default bucket location.
-- These queries use the existing _AllLogs view and do not enforce access control.

-- Logical team isolation. Each query is independent; these are not IAM views.
SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team_id, json_payload
FROM `PROJECT_ID.LOCATION._Default._AllLogs`
WHERE resource.type = 'cloud_run_revision'
  AND JSON_VALUE(json_payload.team_id) = 'team-payments'
ORDER BY timestamp DESC;

SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team_id, json_payload
FROM `PROJECT_ID.LOCATION._Default._AllLogs`
WHERE resource.type = 'cloud_run_revision'
  AND JSON_VALUE(json_payload.team_id) = 'team-network'
ORDER BY timestamp DESC;

SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team_id, json_payload
FROM `PROJECT_ID.LOCATION._Default._AllLogs`
WHERE resource.type = 'cloud_run_revision'
  AND JSON_VALUE(json_payload.team_id) = 'team-cyber'
ORDER BY timestamp DESC;

SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team_id, json_payload
FROM `PROJECT_ID.LOCATION._Default._AllLogs`
WHERE resource.type = 'cloud_run_revision'
  AND JSON_VALUE(json_payload.team_id) = 'team-support'
ORDER BY timestamp DESC;

-- Distinct service names and span IDs in the same trace; inspect incomplete traces.
SELECT trace,
  ARRAY_AGG(DISTINCT JSON_VALUE(json_payload.service_name) IGNORE NULLS) AS services,
  COUNT(DISTINCT span_id) AS distinct_span_ids
FROM `PROJECT_ID.LOCATION._Default._AllLogs`
WHERE resource.type = 'cloud_run_revision' AND trace IS NOT NULL
  AND JSON_VALUE(json_payload.service_name) IN
    ('agent-observability-lab', 'mock-mcp-server')
GROUP BY trace
HAVING COUNT(DISTINCT JSON_VALUE(json_payload.service_name)) = 2
  AND COUNT(DISTINCT span_id) >= 2;

-- Count visible unmasked SSNs, card-like numbers and emails in log messages.
-- A zero result is not proof of complete DLP coverage or of access isolation.
WITH audit AS (
  SELECT REGEXP_CONTAINS(COALESCE(JSON_VALUE(json_payload.message),
    JSON_VALUE(json_payload.textPayload), text_payload, ''),
    r'(\b[0-9]{3}-[0-9]{2}-[0-9]{4}\b|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|(^|[^A-Za-z0-9])([0-9][ -]?){12,18}[0-9]([^A-Za-z0-9]|$))'
  ) AS potentially_unmasked
  FROM `PROJECT_ID.LOCATION._Default._AllLogs`
  WHERE resource.type = 'cloud_run_revision'
)
SELECT COUNT(*) AS inspected_events,
  COUNTIF(potentially_unmasked) AS potentially_unmasked_events,
  100 * SAFE_DIVIDE(COUNTIF(potentially_unmasked), COUNT(*)) AS potential_leak_pct
FROM audit;
