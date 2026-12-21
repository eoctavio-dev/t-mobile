# Laboratorio de agentes

Primera etapa del laboratorio de gobernanza y observabilidad para agentes:
una aplicación FastAPI con un endpoint de salud.

## Requisitos

- Python 3.11

## GEAP v17: detector de degradación

`v17.breaking_point` proporciona un detector por arquitectura para muestras
observadas. Identifica tres muestras consecutivas sobre el SLA de P95, tres
muestras de backlog sobre el umbral sin descenso, aceptación inferior al 99 %
o pérdida de trazas superior al umbral configurado. Los valores ausentes no
cuentan como degradación; los cambios de escenario o tier y los intervalos
faltantes reinician las secuencias. El primer punto detectado se conserva e
incluye el porcentaje de aceptación observado, o `null` si no está disponible.

La interfaz preliminar se inicia con `uvicorn v17.app:app`. Expone el catálogo
de escenarios, arquitecturas y perfiles, pero **no ejecuta campañas**:
`POST /api/start` devuelve 503 hasta que exista un motor real instrumentado.
El catálogo de escenarios procede del simulador v16 y no demuestra que esas
fallas puedan inyectarse en infraestructura real. Tampoco se ha implementado
la persistencia en GCS, la recuperación ni el ranking.

El diseño solicitado utiliza estado en memoria: una instancia de Cloud Run
puede terminar o reiniciarse y perder una corrida antes de subirla a GCS;
el almacenamiento histórico al finalizar no proporciona recuperación. Un
servicio público sin autenticación permitiría a cualquier persona iniciar
cargas cuando se habilite el motor. No desplegar ni habilitar ejecuciones
sin revisar esos riesgos y los límites operativos.

El contexto de construcción para `v17/Dockerfile` es la raíz del repositorio:
`docker build -f v17/Dockerfile -t geap-v17 .`. Tras completar y validar el
motor, el despliegue solicitado sería en `t-mobile-geap-sbox`, región
`us-central1`, con `--allow-unauthenticated --no-cpu-throttling --timeout 3600
--memory 2Gi --cpu 2`; todavía no se ha desplegado.

## Preparación

Desde la raíz del proyecto:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Para ejecutar las pruebas, y después de actualizar el repositorio si cambiaron
las dependencias, instala también los requisitos de desarrollo en ese mismo
entorno virtual: `python -m pip install -r requirements-dev.txt`.

## Ejecutar el servicio

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

En otra terminal, comprobar el endpoint:

```bash
curl -i http://127.0.0.1:8000/health
```

La respuesta es HTTP 200 con el cuerpo:

```json
{"status": "healthy", "service": "agen-simulator"}
```

## Agentes simulados

Cinco agentes lógicos estáticos (sin modelos reales). La latencia de cada
invocación es dinámica: `base_latency_ms` ± 50 %.

```bash
curl http://127.0.0.1:8000/agentes
curl -X POST http://127.0.0.1:8000/agentes/agent-support-0001/invoke \
  -H "Content-Type: application/json" \
  -d '{"prompt": "hola", "test_request_id": "req-001"}'
```

`test_request_id` es opcional; si falta se genera un UUID. Un agente
inexistente devuelve 404.

## Propagación W3C y logs correlacionados

`POST /agentes/{agent_id}/invoke` propaga el contexto W3C TraceContext de
extremo a extremo:

- `app/telemetry.py` registra `TraceContextTextMapPropagator` con
  `set_global_textmap`.
- El span `agent.invoke` hereda el `trace_id` del header `traceparent`
  entrante (si no llega o es inválido, se genera una traza raíz).
- Antes de cada llamada MCP se hace `inject` del contexto activo; la
  herramienta lo reconstruye con `extract` y su span hijo conserva el mismo
  `trace_id`.
- La PII (SSN y correos) se redacta antes de construir el log
  (`app/dlp.py`), que se emite como JSON estructurado con
  `logging.googleapis.com/trace` y `logging.googleapis.com/spanId`.
- `telemetry_debug` reporta `trace_id`, `span_id` del span MCP,
  `correlated` (true si coincide con el `traceparent` recibido) y
  `structured_log`.

Probar con `make run` (puerto 8080) y, en otra terminal:

```bash
curl -s -X POST http://127.0.0.1:8080/agentes/agent-payments-0001/invoke \
  -H "Content-Type: application/json" \
  -H "traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01" \
  -d '{"prompt": "cliente 123-45-6789 solicita saldo"}'
```

En `telemetry_debug` debe aparecer `"trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"`,
`"correlated": true` y `"structured_log": true`, con el SSN enmascarado como
`[REDACTED_SSN]` en `log_payload`.

## Comandos make

Con el entorno virtual activado (`source .venv/bin/activate`):

| Comando             | Propósito                                                                      |
| ------------------- | ------------------------------------------------------------------------------ |
| `make install`      | Instala `requirements.txt` y `requirements-dev.txt`.                           |
| `make run`          | Levanta el servicio con uvicorn en `http://127.0.0.1:8080`.                    |
| `make test`         | Ejecuta todas las pruebas unitarias.                                           |
| `make test-v16`     | Ejecuta las pruebas de V16 con pytest.                                        |
| `make coverage`     | Ejecuta las pruebas con cobertura de ramas; falla si el total es menor a 90 %. |
| `make lint`         | Valida el código con `ruff check .`.                                           |
| `make format-check` | Valida el formato con `ruff format --check .` sin modificar archivos.          |
| `make verify`       | Ejecuta `lint`, `format-check`, `test`, `coverage` y `test-v16`.                |
| `make benchmark`    | Carga concurrente sintética contra las 3 estrategias y tabla comparativa.      |
| `make benchmark-matrix` | Corre la matriz Logging x OTel y genera `datasets/`.                       |

El workflow [CI](.github/workflows/ci.yml) ejecuta `make install` y
`make verify` en cada pull request y push hacia `main`. El job final
`ci-success` solo pasa si todos los jobs del pipeline terminan en success; la
protección de la rama `main` exige ese check, por lo que no se puede hacer
merge si el pipeline falla.

## Métricas, tráfico sintético y estrategias

### `GET /metrics/summary`

Resumen por patrón arquitectónico leído del `InMemoryMetricReader`
(`app/metrics.py`): `total_requests`, `errors` (HTTP >= 400), `loss_total` y
`telemetry_loss` por motivo, `inflight` y `p50_ms`, `p95_ms`, `p99_ms`
(interpolados desde los buckets del histograma `agent.request.duration_ms`).
Instrumentos: `agent.request.duration_ms`, `agent.requests.total`,
`agent.telemetry.loss_total` y `agent.inflight.requests`. Las etiquetas son de
baja cardinalidad (`team_id`, `arch_pattern`, `status_class`/`http_status`);
`agent_id` y `test_request_id` nunca son etiquetas.

### Generador sintético (Faker)

`SyntheticPromptFactory` (`app/synthetic_generator.py`, `Faker("en_US")`) crea
prompts por dominio (`payments`, `support`, `network`, `cyber`) con SSN, correo
y teléfono falsos, y devuelve `prompt` + `expected_pii` para auditar que ningún
valor aparezca en texto plano en los logs. `app/dlp.py` enmascara SSN, correos
y teléfonos.

### Estrategias (`X-Arch-Pattern`)

| Valor                    | Comportamiento                                                           |
| ------------------------ | ------------------------------------------------------------------------ |
| `hybrid_otel` (default)  | DLP local, W3C intacto, sin límite de Log Sinks.                         |
| `centralized`            | Semáforo DLP central (429) y límite de Log Sinks (507) bajo saturación. |
| `broken_otel`            | Pierde la propagación W3C, logs sin correlación y límite de Sinks (507). |

Un valor desconocido devuelve `400`. `make benchmark` lanza 60 peticiones
(concurrencia 20) por patrón y imprime la tabla comparativa.

## Matriz de estrategias y datasets

Dos ejes ortogonales (`app/strategies.py`), elegibles con las cabeceras
`X-Logging-Strategy` y `X-Otel-Strategy` en `POST /agentes/{id}/invoke`:

| Eje A (`X-Logging-Strategy`) | Comportamiento                                                  |
| ---------------------------- | --------------------------------------------------------------- |
| `centralized_sinks`          | DLP central *después* de formatear el log (`jsonPayload` -> `textPayload`, sin trace/spanId), cola con semáforo (429) y Log Sinks (507). |
| `decentralized_sinks`        | DLP local, pero Log Sinks con cuota (507).                      |
| `hybrid_log_views`           | DLP local pre-logger y Log Views por `agent_id`/`team_id`.      |

| Eje B (`X-Otel-Strategy`) | Comportamiento                                                        |
| ------------------------- | --------------------------------------------------------------------- |
| `broken_otel`             | Sin extract/inject W3C; logs `textPayload` sin trace/spanId.          |
| `partial_otel`            | W3C hasta el agente; se pierde el contexto al invocar herramientas.   |
| `w3c_full_otel`           | Gateway -> Agent -> MCP con `jsonPayload` y correlación intacta.      |

`X-Arch-Pattern` sigue funcionando: `centralized` = `centralized_sinks` +
`w3c_full_otel`, `broken_otel` = `decentralized_sinks` + `broken_otel`,
`hybrid_otel` (default) = `hybrid_log_views` + `w3c_full_otel`.

`DeterministicModelAdapter` (`app/agent_engine.py`) elige por reglas de dominio
la herramienta principal (`selected_tool`, siempre dentro de `allowed_tools`);
se siguen ejecutando todas las permitidas. Cada herramienta MCP tiene latencia
estocástica (`base_ms`, `jitter_ms`, `spike_probability`, `spike_multiplier`) y
marca `mcp.tool.had_spike` en su span.

`make benchmark-matrix` (o `POST /benchmark/matrix` con
`{"runs": 3, "requests_per_run": 20, "concurrency": 20}`) ejecuta las 9
combinaciones y escribe `requests_dataset.csv`/`.jsonl` y
`summary_dataset.csv` (columnas en [datasets/README.md](datasets/README.md)).
Por defecto el directorio es `/tmp/datasets`; usa `DATASET_DIR=datasets` para
escribir en el proyecto. Los archivos de `/tmp` son temporales y locales a cada
instancia de Cloud Run. La respuesta incluye `request_rows`, `summary_rows`,
`ranking` (menor `pii_leak_pct`, mayor éxito, mayor
correlación, menor P95/P99) y `recommended_combination`. Los percentiles se
calculan sobre peticiones exitosas; `e2e_correlation_pct` cuenta como no
correlacionadas las rechazadas. Cada petición crea un span padre W3C propio;
en modo remoto se comprueba que los identificadores entrante, del agente y del
servidor MCP coincidan, y que no haya fallback. La métrica también exige logs
estructurados: por eso `centralized_sinks` puede dar 0 % incluso con W3C.

### Escalado, cuotas y saltos (v0.06.01)

- Saltos `gateway.route` -> `model_armor.screen` -> `agent.invoke` -> `mcp.tool.*`
  encadenados en la misma traza solo si la estrategia propaga W3C.
- `Quotas` (`app/strategies.py`): `dlp_slots`, `dlp_queue_limit`,
  `dlp_service_ms`, `sink_active_limit`, `sink_agent_quota`. Son **supuestos del
  laboratorio**, no cuotas reales de GCP; los valores por defecto no limitan.
- Métrica `agent.mcp.tool.duration_ms` por herramienta y patrón; `GET
  /metrics/summary` incluye `tools` (llamadas, picos, P95).
- `make benchmark-scaling` (o `POST /benchmark/scaling`) barre agentes
  (virtuales) x concurrencia x 9 combinaciones y escribe
  `/tmp/datasets/scaling_dataset.csv` por defecto. La respuesta incluye
  `request_rows` con `agents` y `concurrency`, y `summary_rows` (también
  disponible como `rows`).

Para cargar resultados desde Cloud Shell, guarda la respuesta JSON de una
petición autorizada al endpoint y convierte las filas a JSONL:

```bash
jq -c '.request_rows[]' response.json > request_rows.jsonl
jq -c '.summary_rows[]' response.json > summary_rows.jsonl
bq load --source_format=NEWLINE_DELIMITED_JSON --autodetect \
  telemetry_lab.benchmark_requests request_rows.jsonl
```

Usa una tabla con esquema compatible: estas filas no tienen el mismo esquema
que `simulation_traces`. El tamaño de la respuesta crece con el benchmark y
puede superar los límites de Cloud Run; reduce los parámetros para cargas
grandes. La aplicación no publica actualmente estas filas en Pub/Sub.

## Backend de telemetría, Cloud Logging y Docker (v0.07)

Variables de entorno (se leen al iniciar):

| Variable            | Default                  | Descripción                                                    |
| ------------------- | ------------------------ | -------------------------------------------------------------- |
| `TELEMETRY_BACKEND` | `memory`                 | `memory` (exporters en memoria) o `gcp` (Cloud Trace/Monitoring). |
| `GCP_PROJECT_ID`    | `lab`                    | Proyecto usado en `projects/<id>/traces/<trace_id>` y en los exporters. |
| `OTEL_SERVICE_NAME` | `agent-observability-lab`| `service.name` de los recursos OTel.                            |
| `ENABLE_CLOUD_TRACE` | `true`                  | `false` desactiva la exportación de Cloud Trace y conserva spans en memoria. |
| `ENABLE_OTEL_COLLECTOR` | `false`               | `true` exporta trazas por OTLP/HTTP al Collector y tiene precedencia sobre el backend de trazas. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://127.0.0.1:4318/v1/traces` | URL completa de exportación OTLP/HTTP. |
| `ENABLE_CLOUD_MONITORING` | `false`           | `true` activa el exportador periódico de métricas de Cloud Monitoring para el backend `gcp`. |
| `DATASET_DIR`       | `/tmp/datasets`          | Directorio de salida para los archivos de benchmark. |

Con `memory` (CI, `make verify`, benchmarks) todo corre offline. Con `gcp` se usa
`CloudTraceSpanExporter` (batch) con `GoogleCloudResourceDetector`, salvo que se
desactive. El `CloudMonitoringMetricsExporter` periódico solo se activa con
`ENABLE_CLOUD_MONITORING=true`, independientemente de Cloud Trace;
`/metrics/summary` siempre se alimenta de un lector en memoria. Si falla la
inicialización de un exportador, se registra un
warning y se vuelve al backend en memoria (`app/telemetry.py`, `app/metrics.py`).
En el sandbox sin permiso `cloudtrace.traces.patch`, configura
`ENABLE_CLOUD_TRACE=false` en el entorno de Cloud Run y reinicia la revisión:
las trazas no se enviarán a Cloud Trace. Terraform también configura
`ENABLE_CLOUD_MONITORING=false` en ambos contenedores para evitar exportaciones
gRPC rechazadas por IAM; los paneles usan métricas basadas en logs. Habilitar
el exportador directo requiere permisos y no concede IAM automáticamente.
La configuración del Collector está en `infra/otel/otel-collector-config.yaml`.
La exportación OTLP no usa el exporter en memoria ni garantiza la entrega:
requiere Collector y permisos de escritura en Cloud Trace.

Los logs salen por **stdout**, una línea JSON por evento (`app/logging_gcp.py`):

```json
{"severity": "INFO", "message": "mcp tool call prompt=...", "agent_id": "agent-payments-0001",
 "team_id": "team-payments", "project_id": "my-proj", "tool_name": "refund_lookup",
 "logging_strategy": "hybrid_log_views", "otel_strategy": "w3c_full_otel", "mcp_had_spike": false,
 "logging.googleapis.com/trace": "projects/my-proj/traces/<trace_id>",
 "logging.googleapis.com/spanId": "<span_id>", "logging.googleapis.com/trace_sampled": true}
```

Con logs no estructurados (DLP post-logger) solo se emiten `severity` y `textPayload`.

Contenedor (multi-stage, `python:3.11-slim`, usuario `appuser`, puerto `8080`):

```bash
make docker-build   # docker build -t agent-observability-lab:local .
make docker-smoke   # arranca el contenedor y consulta /health
docker run --rm -p 8080:8080 -e TELEMETRY_BACKEND=memory agent-observability-lab:local
```

La misma imagen arranca el servidor MCP con
`-e APP_MODULE=mcp_server.main:app`.

## Servidor MCP remoto (v0.08)

`mcp_server` expone `GET /health` y `POST /mcp/rpc` con JSON-RPC 2.0:
`tools/list` devuelve el catálogo y `tools/call` recibe `name`, `arguments` y
`_meta`. Se aceptan `traceparent`/`tracestate` en cabeceras HTTP o en `_meta`;
las cabeceras tienen prioridad. Los argumentos se redactan antes del log.
La respuesta de `tools/call` incluye `mcp_trace_id` y `mcp_span_id`.
Es un servidor simulado limitado a estos métodos JSON-RPC, no una
implementación completa del protocolo MCP (no incluye inicialización ni SSE).

| Variable | Default | Uso |
| --- | --- | --- |
| `APP_MODULE` | `app.main:app` | Módulo Uvicorn de la imagen; `mcp_server.main:app` para MCP. |
| `MCP_MODE` | `local` | `local` ejecuta herramientas en proceso; `remote` usa HTTP. |
| `MCP_SERVER_URL` | sin default | URL base del servidor cuando `MCP_MODE=remote`. |
| `MCP_AUTH_TOKEN` | sin default | Token bearer opcional para el servidor MCP; requiere HTTPS. |
| `MCP_FORWARD_AUTH` | `true` | Reenvía al MCP el token de la petición entrante; `false` lo desactiva. |

Con `remote`, el agente propaga `traceparent` y `tracestate` solo con
`w3c_full_otel`. `partial_otel` y `broken_otel` rompen el contexto hacia MCP
intencionalmente. Para HTTPS, la prioridad de autenticación es:
`X-MCP-Auth-Token` (token directo o `Bearer`), `Authorization: Bearer` de la
petición entrante, `MCP_AUTH_TOKEN` y, finalmente, un ID token obtenido con
audiencia `MCP_SERVER_URL`. Los benchmarks también reenvían el token a sus
invocaciones internas mediante contexto asíncrono aislado por petición; la
cabecera explícita se vuelve a establecer al cruzar el límite ASGI interno.
Si no se puede obtener un token se registra un warning.
Las credenciales solo se envían a destinos HTTPS: configura `MCP_SERVER_URL`
únicamente con un servidor de confianza, o desactiva el reenvío con
`MCP_FORWARD_AUTH=false`.

El fallback conserva los spans, logs sanitizados y métricas locales, pero no
representa un salto remoto real: la herramienta incluye `mcp_fallback: true`
y `mcp_fallback_reason: "remote_http_403"`,
`telemetry_debug` también indica el motivo, la correlación E2E es `false` y la métrica `mcp_access_denied` registra el
rechazo. Se necesita `roles/run.invoker` para que la invocación realmente
alcance el servidor MCP; el fallback no cambia los permisos IAM.
Los demás errores HTTP y de conexión se propagan.

Prueba offline entre aplicaciones ASGI: `make smoke-remote-mcp`. Para probar
dos procesos HTTP locales, ejecuta `make run-mcp` en una terminal y, en otra:

```bash
MCP_MODE=remote MCP_SERVER_URL=http://127.0.0.1:8081 MCP_FORWARD_AUTH=false make run
```

En una tercera terminal:

```bash
curl -sS http://127.0.0.1:8080/agentes/agent-payments-0001/invoke \
  -H 'Content-Type: application/json' \
  -H 'traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01' \
  -H 'X-Otel-Strategy: w3c_full_otel' -d '{"prompt":"invoice"}'
```

`telemetry_debug.agent_trace_id` debe coincidir con `mcp_trace_id` de cada
herramienta; los `mcp_span_id` son distintos de `agent_span_id`.

### Sidecar en Cloud Run

Terraform ejecuta `agent`, `mcp-sidecar` y `otel-collector` en la misma instancia de
`agent-observability-service`. El sidecar escucha en `127.0.0.1:8081`; el
agente espera a que pase su probe `/health` antes de iniciar. El tráfico entre
contenedores no pasa por el proxy IAM de Cloud Run ni requiere `setIamPolicy`.
La entrada al servicio agente sigue protegida por IAM. `MCP_FORWARD_AUTH=false`
evita reenviar la credencial entrante al sidecar HTTP; tampoco debe configurarse
`MCP_AUTH_TOKEN` para esa URL, pues los tokens requieren HTTPS.

Ambos contenedores desactivan el exporter directo con `ENABLE_CLOUD_TRACE=false`
y activan OTLP/HTTP hacia el Collector local. El Collector aplica tail sampling:
prioriza errores y veredictos BLOCKED/FLAGGED y muestrea el 10 % del tráfico
restante. Límites de memoria, fallos de red, plazos o permisos aún pueden causar
pérdida: las políticas no garantizan entrega. La validación del exportador
Google Cloud y los permisos IAM sigue pendiente en GCP real.
El agente usa 2 CPU/2 GiB, MCP 1 CPU/1 GiB y el Collector 1 CPU/512 MiB;
Cloud Run usa de 1 a 10 instancias y CPU activa fuera de solicitudes. Esto
genera costos incluso sin tráfico y no garantiza ausencia de OOM.

`make deploy` y `make update` construyen y suben las imágenes del agente y del
Collector. El Collector necesita `cloudtrace.traces.patch`; la escritura en
BigQuery también requiere permisos existentes. Terraform no los concede.

Se mantiene el servicio independiente `mock-mcp-server` para pruebas aisladas;
no participa en el camino del sidecar. Su exportación de Cloud Trace se puede
habilitar con `TF_VAR_mcp_enable_cloud_trace=true`. Acceder directamente al
servicio independiente requiere permisos IAM y un token con audiencia válida.
Por ejemplo, con autorización ya concedida:

```bash
MCP_URL="$(terraform -chdir=infra/terraform output -raw mcp_server_url)"
curl -sS "${MCP_URL}/mcp/rpc" \
  -H "Authorization: Bearer $(gcloud auth print-identity-token)" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Para verificar la matriz en Cloud Run, configura `AGENT_URL` con la URL del
servicio agente y obtén `AGENT_TOKEN` con audiencia aceptada y permiso para
invocarlo. No publiques el token ni lo guardes en archivos. Con `jq` instalado:

```bash
curl -fsS "${AGENT_URL}/agentes/agent-payments-0001/invoke" \
  -H "Authorization: Bearer ${AGENT_TOKEN}" \
  -H 'Content-Type: application/json' \
  -H 'traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01' \
  -H 'X-Otel-Strategy: w3c_full_otel' -d '{"prompt":"invoice"}' |
  jq -e '.telemetry_debug.agent_trace_id as $t |
    .telemetry_debug.correlated == true and
    all(.tools_executed[]; .mcp_fallback == false and .mcp_trace_id == $t)'

curl -fsS "${AGENT_URL}/benchmark/matrix" \
  -H "Authorization: Bearer ${AGENT_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"runs":1,"requests_per_run":3,"concurrency":3}' |
  jq '.summary_rows[] | select(.combination_id == "hybrid_log_views+w3c_full_otel") |
    {success_rate_pct, e2e_correlation_pct}'
```

En condiciones sin errores ni saturación, `hybrid_log_views+w3c_full_otel`
debe mostrar correlación E2E del 100 %; `partial_otel` y `broken_otel` deben
mostrar 0 %. Un fallo del sidecar, una petición rechazada o logs sin correlación
reducirán el porcentaje. La configuración no garantiza el resultado en GCP
sin desplegarlo y probarlo.

## Gobernanza y probes E2E (v0.09)

El catálogo [log_analytics_queries.sql](infra/observability/log_analytics_queries.sql)
usa `_Default._AllLogs`; sustituye `PROJECT_ID` y `LOCATION` por los valores
del bucket y habilita Log Analytics para el bucket existente si aún no está
habilitado. Los [filtros por equipo](infra/observability/logging_filters.json)
son filtros lógicos, **no controles de acceso**: no se crean buckets, vistas ni
sinks por equipo. La consulta de DLP busca patrones comunes sin enmascarar; un
resultado de cero no demuestra ausencia de toda PII.

`GET /governance/team-view/{team_id}` admite `team-payments`, `team-network`,
`team-cyber` y `team-support`. Con `TELEMETRY_BACKEND=memory` inspecciona los
últimos 5000 eventos estructurados compartidos por todos los equipos de la
instancia; con `gcp` consulta hasta 5000 entradas de `_Default/_AllLogs` en
`global` mediante Cloud Logging. El parámetro opcional `limit` acepta valores
entre 1 y 5000 y selecciona las entradas más recientes del equipo. En memoria
se devuelven en orden de captura; Cloud Logging usa orden descendente. La
cuenta de ejecución necesita permisos de lectura de la vista. Se devuelve
`source` y `truncated`; los conteos y porcentajes representan únicamente las
entradas devueltas, no un total histórico. En memoria `truncated` indica que el
límite omitió entradas o que algún evento del equipo fue expulsado del buffer
compartido desde el inicio del proceso, incluso si otros equipos causaron esa
expulsión. En Cloud Logging indica que hay entradas o páginas adicionales. La correlación cuenta eventos cuya
traza coincide con un evento de solicitud completa correlacionada; trazas
incompletas o logs sin `team_id` no pueden contabilizarse. Las entradas se
sanitizan antes de devolverlas. Si falla la consulta a Cloud Logging, se emite
un warning y se usa el buffer local con `source=instance_memory`: solo contiene
eventos recientes de la instancia que responde y puede estar vacío o truncado;
no representa todas las instancias ni garantiza que los probes encadenados
lleguen a la misma instancia. Una configuración de proyecto inválida sigue
produciendo HTTP 503. La ingestión de Cloud Logging puede tardar. Cloud Run IAM
protege el servicio, pero este endpoint no
implementa autorización por equipo: cualquier invocador autorizado puede
consultar los cuatro equipos.

## Gateway y guardrails simulados (v0.10)

`POST /gateway/v1/invoke` recibe `{"agent_id": "agent-payments-0001",
"prompt": "invoice"}` y aplica reglas locales antes y después de invocar el
agente. Detecta las frases de inyección incluidas en el laboratorio, claves
AWS de ejemplo, Bearer largos y claves privadas; bloquea SSN y tarjetas en
entrada y secretos o PII sin enmascarar en cualquier campo de la respuesta.
Un bloqueo devuelve HTTP 403 con `armor_verdict=BLOCKED`. Los eventos
`model_armor_decision` incluyen equipo, modo, regla, latencia y trace/span IDs,
sin guardar el contenido inspeccionado.

El modo predeterminado `X-Model-Armor-Mode: enforce` bloquea coincidencias.
`audit_only` devuelve `FLAGGED` pero **permite el contenido**, incluso posibles
secretos y PII; solo es adecuado para pruebas con datos sintéticos.
Estas reglas determinísticas son una simulación, **no** el servicio gestionado
Google Cloud Model Armor, y no detectan todos los ataques o tipos de datos.
Tampoco son un perímetro obligatorio: `/agentes/{agent_id}/invoke` sigue
accesible directamente y el cliente puede seleccionar `audit_only`. No usar
como control de seguridad de producción ni como autorización por equipo.

El cliente independiente envía ejemplos sintéticos para los cuatro equipos y
muestra veredictos y correlación. Usa `CLOUD_RUN_URL` y `TOKEN` si existen;
de lo contrario resuelve la URL y el token con `gcloud`. Para probar localmente
sin token:

```bash
make demo-client DEMO_CLIENT_ARGS='--base-url http://127.0.0.1:8080 --token ""'
```

Para Cloud Run, `TOKEN` debe ser un token de identidad aceptado para el
servicio; no lo publiques ni lo guardes en archivos.

## Consola ejecutiva (v0.11)

Inicia el servicio con `make run` y abre `http://127.0.0.1:8080/ui`. La
consola consulta `/governance/overview`, muestra equipos y trazas, permite
probar el gateway y presenta la última matriz ejecutada en esa instancia.
Se actualiza cada 10 segundos; una respuesta fallida se muestra como error.
Para Cloud Run privado, la página y sus peticiones necesitan acceso autorizado
(por ejemplo, un proxy autenticado). El campo opcional acepta un token de
identidad para las peticiones posteriores, lo mantiene solo en la página y
requiere HTTPS salvo en loopback. No resuelve por sí solo la autenticación
necesaria para cargar inicialmente `/ui`.

El overview usa el buffer local de hasta 5000 eventos: `total_requests` cuenta
invocaciones de agente completadas, no bloqueos previos ni errores de admisión.
Las tasas W3C y fallback usan solicitudes completadas en ese buffer; fallback
solo incluye las que tienen el campo observado, cuyo denominador se publica.
Una tasa sin denominador es `null`. Los conteos de Armor son **decisiones** de
entrada/salida, no solicitudes; `pii_leaks_total` cuenta patrones en eventos
del buffer, no demuestra ausencia de PII. Los estados de equipo indican datos
ausentes, patrones detectados o no detectados, no cumplimiento certificado.
`metrics_by_pattern` contiene métricas OTel acumuladas desde el reinicio y
puede diferir de la ventana del buffer. El flag `truncated` indica que ya se
expulsó algún evento, no simplemente que el buffer está lleno. Las métricas, eventos y última matriz pertenecen a la
instancia que responde y se pierden al reiniciarse; una instancia distinta
puede servir cada petición. La consola no añade autorización por equipo ni
convierte los guardrails simulados en un perímetro obligatorio.

Terraform añade métricas basadas en logs y el dashboard
`T-Mobile AI Agent Governance & OTel Correlation`. El porcentaje usa eventos
de solicitud completa correlacionados frente al total, con la misma limitación
de logs estructurados que el benchmark. Las latencias MCP son distribuciones
por equipo y herramienta; `agent_dlp_redactions_total` es una distribución
cuyo **sum** representa la cantidad de redacciones, no el número de solicitudes.
Los paneles de salud muestran respuestas a los probes por contenedor, no una
garantía de disponibilidad: ausencia de datos puede indicar falta de tráfico,
ingestión o permisos. Crear métricas y dashboards requiere los permisos
correspondientes, no concedidos por este Terraform.

Los probes requieren un despliegue remoto MCP funcional; no consideran éxito un
fallback ni el simulador local. La URL se elige con `--base-url`, `AGENT_URL`,
`CLOUD_RUN_URL` o `gcloud`, en ese orden; el token usa `--token`, `TOKEN` o
`gcloud`. El token debe
tener audiencia aceptada y permiso de invocación. No lo publiques ni lo guardes
en archivos. `PROJECT_ID` y `REGION` seleccionan el servicio al resolver la URL.
Sin `PROJECT_ID` ni `--project`, se usa el proyecto configurado en `gcloud`,
o `t-mobile-geap-sbox` si está vacío.

```bash
make probe-w3c
make probe-broken
make probe-governance
make probe-armor
make probe-ui
make probe-matrix
make probe-scaling
make probe-chain STAGE=v0.09
make probe-compare
# También se puede elegir explícitamente la URL (TOKEN viene del entorno):
python scripts/e2e_probe.py --base-url "$AGENT_URL" w3c
```

El argumento opcional `--token` existe para automatización, pero puede quedar
visible en la lista de procesos; evita usarlo en máquinas compartidas.
`probe-governance` genera tráfico para payments y cyber y espera brevemente la
ingestión; falla si no hay entradas, están truncadas o los equipos no coinciden.
Los probes reintentan respuestas HTTP 502, 503 y 504 hasta tres intentos,
esperando 2 y 4 segundos. Los probes y campañas reintentan errores transitorios
de DNS o conexión hasta cuatro veces, con esperas de 0,5, 1, 2 y 4 segundos.
Los errores DNS permanentes y de TLS no se reintentan. Los POST pueden
ejecutarse más de una vez si el servidor procesa una solicitud antes del error.
`probe-chain` ejecuta los nueve probes en secuencia y guarda un snapshot sin
credenciales en `${DATASET_DIR:-/tmp/datasets}/runs`; si `datasets/` existe y
es escribible, copia el snapshot allí. `probe-compare` lee el directorio
`runs` del `DATASET_DIR` activo y muestra `N/A` para snapshots anteriores sin
los probes `armor`, `ui`, `bigquery` o `soak`. Un fallo detiene la cadena y no crea un
snapshot de éxito.

## Campañas y reporte (v0.12)

`make soak-run` ejecuta tráfico sintético por el gateway durante cinco minutos,
en ventanas de 15 segundos. Resuelve la URL igual que los probes (`--base-url`,
`AGENT_URL`, `CLOUD_RUN_URL` o `gcloud`) y usa `TOKEN` o `gcloud`; para local puede usarse
`AGENT_URL=http://127.0.0.1:8080 TOKEN=''`. Por ejemplo:

```bash
make soak-run DURATION=30 INTERVAL=30 PROFILE=steady_enterprise
make soak-run PROFILE=traffic_surge_and_attack
make soak-run PROFILE=otel_drift_incident
make final-report
```

`steady_enterprise` envía tres peticiones por ventana, una de ataque en modo
enforce. `traffic_surge_and_attack` sube de dos a tres peticiones y compara
errores simulados entre sinks centrales e híbridos, con ataques en ambos modos.
Como máximo dos peticiones se ejecutan simultáneamente y los equipos rotan
entre ventanas. `otel_drift_incident` alterna una fase W3C, una fase degradada
y recuperación. Los picos MCP son los efectivamente observados, no se fuerzan;
los rechazos 429/507 dependen de la concurrencia y las cuotas simuladas.
Las ventanas miden P95 de respuestas HTTP 200 y correlación entre esas mismas
respuestas; muestran por separado bloqueos y rechazos. `duration_ms` mide la
ventana hasta completar el flush. La carga busca mantener ventanas inferiores a
3 segundos, pero la red, los reintentos y el servicio pueden superar ese valor;
la duración de la campaña puede exceder lo solicitado si una ventana tarda
más que su intervalo.
El JSON se guarda incrementalmente en `${DATASET_DIR:-/tmp/datasets}`; las
ventanas se envían a `/telemetry/flush-bigquery` y la última recibida aparece
en el overview y `/ui` de esa instancia, junto con hasta 50 ventanas recientes
de la última campaña observada. Las ventanas recibidas también se
guardan localmente por campaña para el reporte del servidor. En Cloud Run,
distintas solicitudes pueden llegar a distintas instancias y sus archivos son
efímeros y separados; estas métricas no son globales ni necesariamente completas.

El flush exporta una selección de campos de eventos del buffer de la instancia
y ventanas a `BIGQUERY_TABLE`. Terraform añade campos anulables a la tabla
existente sin borrar su esquema anterior. En backend `memory`, o ante fallo
de credenciales, red o rechazo de filas de BigQuery, las filas no insertadas
se agregan a `${DATASET_DIR:-/tmp/datasets}/bigquery_buffer.ndjson`; la respuesta
identifica el fallback y las filas procesadas. `events_dropped=true` indica
que el buffer acotado se desbordó antes del flush. El archivo es local,
efímero en Cloud Run y **no se reintenta automáticamente**. Las llamadas
concurrentes se serializan dentro de una instancia, no entre instancias; una
respuesta perdida o una caída durante el envío puede causar duplicados.
No se incluye el prompt en las filas exportadas.

`make final-report` lee snapshots y campañas del `DATASET_DIR` **local** y
escribe `docs/ARCHITECTURE_BENCHMARK_REPORT.md`; el endpoint
`/reports/architecture-summary` devuelve Markdown con los archivos accesibles
al servidor. Las etapas ausentes se indican, no se inventan. El reporte incluye
consultas BigQuery y Cloud Log Analytics. `make probe-bigquery` comprueba el
flush y `make probe-soak` ejecuta dos ventanas; ambos se incluyen en la cadena.
Como todas las rutas de gobernanza, requieren controles externos de acceso;
no convierten el gateway simulado en un perímetro de seguridad.

## Escala instrumentada (v0.13)

`make real-scale-50k` envía 50.000 solicitudes con identificadores de agente
distintos y distribuidos entre las nueve combinaciones, no 50.000 solicitudes
por combinación. El ejecutor limita el inicio de solicitudes HTTP a 75/s y 40
workers por defecto en el perfil uniforme; todos los reintentos también
consumen el límite.
Los límites se aplican al proceso ejecutor, no a todas las instancias o a las
escrituras de Cloud Logging, Trace o BigQuery. Una corrida completa tarda al
menos unos 11 minutos y puede generar consumo y costos significativos.

Para la prueba local, inicia MCP con `SCALE_MODE=true make run-mcp` y, en otra
terminal, el agente con `SCALE_MODE=true MCP_MODE=remote
MCP_SERVER_URL=http://127.0.0.1:8081 MCP_FORWARD_AUTH=false make run`.
Para exportar spans, configura también un Collector accesible y
`ENABLE_OTEL_COLLECTOR=true` en ambos procesos.

```bash
# Pruebas pequeñas sin cargar a BigQuery:
AGENT_URL=https://SERVICE_URL make real-scale-50k AGENTS=18 CONCURRENCY=4 RPS=10 BQ_TABLE=''
AGENT_URL=http://127.0.0.1:8080 TOKEN='' make real-scale-50k AGENTS=18 SEED=101 BQ_TABLE=''
```

`SEED` (por defecto 42, o `--seed` en la CLI) reproduce el plan de agentes,
patrones y ataques. Cada identificador conserva el equipo fijo asignado por el
servidor; solo varía su orden. El JSONL incluye la semilla, el índice del plan,
el indicador de ataque y el modo Armor; con concurrencia, las filas pueden
completarse en otro orden. Las trazas usan entropía criptográfica independiente
de la semilla, y los tiempos y resultados de red no son reproducibles.
Cada fila y el resumen incluyen `idSeed` como cadena. El resumen también suma
los tokens estimados de las filas; si falta un valor, el total correspondiente
es `null`, no cero.

La URL usa `AGENT_URL`, `CLOUD_RUN_URL` o `gcloud`; la CLI también admite
`--base-url`. Sin `TOKEN`, `gcloud` obtiene y renueva el token OIDC cada 12
minutos o ante HTTP 401. Un `TOKEN` inicial no vacío también se renueva mediante
`gcloud`; `TOKEN=''` desactiva la autenticación para pruebas locales. No
publiques el token ni lo pases como argumento visible en procesos.

Los identificadores `agent-00001` a `agent-50000` son perfiles simulados, no
identidades autenticadas ni agentes independientes. El modelo, las herramientas,
Model Armor y estrategias de logging siguen siendo simulaciones del laboratorio.
En `SCALE_MODE=true` se eliminan esperas y cuotas simuladas, se miden tiempos
HTTP reales y se hacen llamadas reales al MCP remoto; no implica integración con
servicios gestionados de Model Armor ni garantiza aislamiento por equipo.
`w3c_full_otel` propaga contexto, `partial_otel` lo omite hacia MCP y
`broken_otel` omite la exportación de spans de aplicación para ese patrón.

Los resultados JSONL se escriben por defecto en `datasets/` relativo al
directorio actual, o en `DATASET_DIR` si está definido; Git ignora estos
archivos. No contienen credenciales ni prompts. Los campos `input_tokens`,
`output_tokens` y `total_tokens` son **estimaciones**, no uso real ni consumo
facturable: el gateway divide los bytes UTF-8 del prompt y de la respuesta
simulada entre cuatro, redondeando hacia arriba. Una entrada bloqueada tiene
salida estimada cero. `token_usage_source` y `lab.gen_ai.usage.is_estimated`
identifican estas estimaciones en el JSONL y el span, respectivamente; si el
servicio no las devuelve, los campos del JSONL son nulos.

Cada fila también registra `gateway_span_id`, `agent_span_id` y los
`mcp_span_ids` remotos observados. Los IDs ausentes o inválidos son `null` y
la lista MCP queda vacía si no se observan IDs remotos; no se usan spans
locales de fallback como evidencia del servicio remoto.
`otel_collector_span_id` solo se registra si el servicio lo proporciona y,
actualmente, no se expone. Estos IDs no prueban ingestión en el collector.

Por defecto, `make real-scale-50k` intenta anexar el JSONL a
`t-mobile-geap-sbox:telemetry_lab.real_scale_50k` mediante `bq load` **solo si
todas las solicitudes se aceptaron**. Esto requiere `bq`, credenciales,
permisos y un dataset existente; puede generar costos. Usa `BQ_TABLE=''` para
deshabilitar la carga o `BQ_TABLE=proyecto:dataset.tabla` para otro destino.
En la CLI, `--bq-table` está vacío por defecto. Un fallo de carga devuelve
error y conserva el archivo local; no se reintenta automáticamente.
Repetir una carga puede duplicar filas. La autodetección de BigQuery examina
una muestra y puede inferir tipos inesperados para campos nulos o cadenas
numéricas como `idSeed`; crea o verifica un esquema compatible antes de usar
los datos para análisis.

El ejecutor reintenta hasta tres veces con pausas de 0,25, 0,5 y 1 segundo
ante errores de conexión o timeout especificados y HTTP 429, 502, 503 o 504.
Un timeout o error HTTP puede ocurrir después de que el servicio procese la
petición: no hay deduplicación, por lo que un reintento puede repetir sus
efectos. También se reintenta una vez tras HTTP 401 con token renovado.

### Fault injection and stage forensics (v0.15.01)

The scale runner supports deterministic cutover, seeded stochastic, and
traffic-coupled fault scenarios:

```bash
FAULT_MODE=load_coupled FAULT_RATE=0.15 FAULT_WINDOW=30:60 \
  make campaign-persistent SEED=42 AGENTS=100 RPS=10 BQ_TABLE=''
```

`--fault-types` accepts a comma-separated subset of `FAULT_TYPES`; campaign
scripts accept the optional positional values after `TRAFFIC_SHAPE`. The
supported simulated fault headers exercise perimeter rejection, agent delay,
trace-context stripping, MCP upstream errors/latency, and modeled collector
span drops. Collector utilization and actual collector drops are not exposed
by the local service; those fields remain `null` unless measured, and the
memory-limiter fault is not selected without a measured utilization above 0.85.
Do not interpret the modeled collector drop as evidence of ingestion or loss
at a managed collector. Enable the lab-only injection endpoint explicitly on
the service with `FAULT_INJECTION_ENABLED=1`; it rejects fault headers by
default.

Each row retains client, agent, and MCP trace IDs and the observed gateway,
agent, and remote MCP span IDs. Missing span IDs are `null`, and MCP span IDs
are recorded per tool call. Collector span IDs remain `null` unless the
service exposes them. `total_execution_duration_s` is recorded in the run
summary after the workers and output stream close; it is not retroactively
written into each streaming row.

Component latency values are observed where the response provides them:
Armor timing is measured in the gateway, orchestration duration comes from the
agent response, and MCP time is aggregated from tool results. Collector timing
is unavailable and remains `null`. Set `COMPUTE_COST_USD_1M`,
`LOGGING_COST_USD_1M`, and `TRACE_COST_USD_1M` to non-negative prices to
populate the cost fields; costs remain `null` if any price is unspecified.
Fault detection and recovery times also remain `null` until corresponding
diagnostic timestamps are supplied.

`scripts/analyze_stage_forensics.py` reads one or more plain or gzip JSONL
campaigns, reports latency distributions, covariance and variance
contributions, trace continuity, the observed first span-drop utilization,
and a Pareto frontier when per-row cost and goodput are available. An optional
reference dataset enables KDE overlap, covariance similarity, and bootstrap
latency intervals:

```bash
python scripts/analyze_stage_forensics.py datasets/*.jsonl.gz \
  --reference-file datasets/reference.jsonl.gz \
  --json-out reports/forensics_stage_analysis.json \
  --csv-out reports/forensics_stage_analysis.csv
make forensics-report DATASETS='datasets/*.jsonl.gz'
```

```sql
SELECT traffic_shape, agents_count, idSeed, total_cost_usd_1m,
       auditable_goodput_rps, latency_ms
FROM `project.dataset.real_scale_50k`
WHERE total_cost_usd_1m IS NOT NULL
ORDER BY total_cost_usd_1m, latency_ms;
```

### Campañas con perfiles temporales (v0.14)

`TRAFFIC_SHAPE` selecciona `uniform_steady`, `periodic_cron_spikes`,
`sawtooth_ramp`, `sinusoidal_diurnal`, `flash_crowd_storm`,
`double_tap_burst`, `adversarial_wave`, `otel_drift_oscillation`,
`heavy_tail_pareto`, `random_walk_markov` o `random_brownian`.
`RPS` es la **tasa base, no un máximo**: algunos perfiles llegan a 3×
(225 solicitudes/s con `RPS=75`), incluidos reintentos. Ajusta la base según
las cuotas disponibles. Las fases se basan en tiempo real; la misma semilla
reproduce la trayectoria estocástica por tiempo, no necesariamente las fases
de cada petición cuando cambian la red o la concurrencia. Los agentes mantienen
su equipo fijo. Durante drift se degradan asignaciones W3C completas; la
distribución de patrones observada puede dejar de estar equilibrada.

```bash
# Sin cargar a BigQuery; requiere el servicio configurado y .venv.
make campaign-persistent SEED=101 AGENTS=18 RPS=10 BQ_TABLE='' TRAFFIC_SHAPE=sawtooth_ramp
# Sesión persistente con una sola campaña:
./scripts/launch_tmux_campaigns.sh single 102 18 4 10 '' random_walk_markov
```

`make campaign-exponential` y `make tmux-campaigns` ejecutan 10 escalas
cruzadas con los 11 perfiles: **110 campañas y 1.124.420 solicitudes**, sin
contar reintentos. Por defecto cargan a BigQuery y pueden generar costos
considerables; usa `BQ_TABLE=''` para desactivar la carga. Los scripts se
detienen ante errores y usan semillas distintas por campaña. Los logs y JSONL
quedan en `datasets/`; los resúmenes sin prompts se escriben en
`reports/summary_idSeed_<seed>.json` y no se sobrescriben. No se hace commit
ni push automático. La muestra y los percentiles se basan en respuestas
observadas; los tokens siguen siendo estimaciones. El lanzador necesita
`tmux` y `.venv` y conserva la ventana al terminar.

Los resultados incluyen
tiempos HTTP, veredictos y correlación observada por IDs devueltos; no prueban
ingestión en Cloud Trace. En escala, cada proceso intenta volcar sus eventos a
BigQuery cada 10 segundos y al salir. Un fallback a disco o evento expulsado se
registra como advertencia: el disco de Cloud Run es efímero y no se reproduce
automáticamente. La ejecución de 50.000 solicitudes, Cloud Run y los servicios
gestionados no se han validado en este entorno.

## Cierre operativo (v0.12.02)

`make closeout` ejecuta en orden `verify`, `demo-client`, una campaña de dos
minutos con perfil `otel_drift_incident`, `probe-chain STAGE=v0.12.02`,
`probe-compare` y `final-report`. Se detiene en el primer fallo. Genera tráfico
real contra el servicio configurado, escribe snapshots y campañas en
`DATASET_DIR`, puede insertar o almacenar filas de telemetría y sobrescribe el
reporte Markdown local. La duración supera los dos minutos por las pruebas y
los benchmarks; puede generar consumo y costos en GCP.

Requiere un servicio autorizado y MCP remoto funcional. Para probar
localmente con ambos procesos activos, exporta `AGENT_URL` y `CLOUD_RUN_URL`
con la misma URL de loopback y `TOKEN=''`; para Cloud Run usa un token de
identidad válido en `TOKEN` y define ambas URL o deja que `gcloud` las resuelva.
No publiques el token ni lo pases como argumento visible en procesos. El
reporte prefiere las campañas completas del ejecutor local a las copias del
servidor, para que el mini-probe no desplace la corrida larga; si no hay
archivos del ejecutor usa la copia disponible del servidor, que puede estar
incompleta o carecer de resultados de flush. La lista de preparación diferencia
las pruebas locales de lo que aún requiere validación real en el sandbox y en
un entorno productivo.

## GCP Infrastructure Lifecycle (`make deploy` / `make update` / `make destroy`)

La infraestructura vive en [infra/terraform/](infra/terraform) y se opera con
`scripts/gcp_lifecycle.sh` (requiere `gcloud`, `terraform` y, para deploy/update,
Docker con el daemon activo; `DRY_RUN=1` solo imprime los comandos). Variables:
`PROJECT_ID` (default `t-mobile-geap-sbox`) y `REGION` (default `us-central1`).

| Comando        | Acción                                                                                             |
| -------------- | -------------------------------------------------------------------------------------------------- |
| `make deploy`  | Valida herramientas y autenticación, inicializa Terraform, crea APIs y Artifact Registry, construye y sube la imagen con Docker local y aplica la topología. |
| `make update`  | Construye y sube con Docker local una imagen con tag `timestamp-gitsha` y aplica `-var image_tag=<tag>`. |
| `make destroy` | Pide confirmación (o `--force`), `terraform destroy` y verifica que no queden los dos servicios Cloud Run. |

Recursos creados:

```text
Cliente -> API Gateway (sa-agent-lab-gateway) -> Cloud Run agent-observability-service
                                                   (sa-agent-lab-runtime, TELEMETRY_BACKEND=gcp)
                                                   -> sidecar MCP en 127.0.0.1:8081
   Cloud Run mock-mcp-server independiente (opcional para pruebas)
   Cloud Run -> Monitoring / Cloud Logging (Cloud Trace deshabilitado por defecto)
   Pub/Sub agent-telemetry-events --(bigquery_config)--> BigQuery telemetry_lab.simulation_traces
        \--> dead letter: agent-telemetry-dlq
Artifact Registry agent-lab (imágenes Docker)
```

En este sandbox, los recursos de IAM restringidos, WIF, el Log Bucket, su sink y
sus vistas están comentados. El workflow de GitHub Actions requiere un WIF
preexistente y autorizado, configurado por un administrador con los secrets
`WIF_PROVIDER` y `WIF_SERVICE_ACCOUNT`; esta configuración ya no lo crea.

El despliegue local requiere credenciales de `gcloud` y ADC para Terraform, y
permiso para subir imágenes al repositorio `agent-lab`. Docker se autentica con
`gcloud auth configure-docker` usando las credenciales activas. La cuenta que
despliega también necesita permiso `iam.serviceAccounts.actAs` para las
identidades usadas por Cloud Run y API Gateway.

Por defecto Cloud Run usa `sa-agent-lab-runtime`; se puede elegir otra cuenta
existente mediante `TF_VAR_runtime_service_account`. Un administrador debe
conceder externamente los permisos necesarios a las identidades: invocación de
Cloud Run para API Gateway, exportación de telemetría y acceso a los servicios
utilizados por el runtime, y permisos de Pub/Sub para BigQuery y dead letter.
El binding de BigQuery a nivel de dataset sigue activo y requiere que el usuario
pueda modificarlo. Sin estos permisos, la creación o el funcionamiento de los
servicios puede fallar. No se habilita el acceso público directo a Cloud Run.

Notas: el estado de Terraform es remoto (`infra/terraform/backend.tf`, bucket
GCS `t-mobile-geap-sbox-tfstate`, prefijo `terraform/state`). El bucket debe
existir antes del primer `make deploy` (se crea fuera de Terraform, p. ej.
`gcloud storage buckets create gs://t-mobile-geap-sbox-tfstate --location=us-central1
--uniform-bucket-level-access` y `gcloud storage buckets update --versioning`
sobre el mismo bucket) y quien ejecute Terraform necesita acceso a él; así
el estado puede compartirse entre ejecuciones autorizadas. El API Gateway sigue
siendo público (sin API key); el permiso de invocación del backend debe
configurarse externamente.

**Antes de aplicar:** si el estado remoto ya contiene recursos ahora comentados,
Terraform puede planificar su eliminación. Revisa `terraform plan` y consulta a
un administrador antes de aplicar o migrar el estado; no se eliminan recursos
automáticamente al editar los archivos. `make deploy` y `make update` ejecutan
`terraform apply -auto-approve`, por lo que no deben usarse antes de revisar
el plan.
Validación sin nube: `terraform -chdir=infra/terraform init -backend=false &&
terraform -chdir=infra/terraform validate`.

## Ejecutar las pruebas

Con el entorno virtual activado:

```bash
make install
make test
```

### Integridad experimental V16

`v16.integrity.artifacts.validate_artifacts(dataset, report)` valida un JSONL
o JSONL gzip contra el campo `requests` de su resumen y devuelve los SHA-256
de ambos archivos sin modificarlos. Un conteo incorrecto o JSON inválido
produce un error. El hash del dataset corresponde a los bytes almacenados,
incluida la compresión. Esto no verifica por sí solo el origen ni la entrega
de los datos.

`v16.integrity.ledger.ExperimentLedger` guarda experimentos y checkpoints en
SQLite, con un espejo JSONL append-only. Una ejecución solo pasa a `COMPLETED`
tras validar los dos artefactos. El índice histórico solo lee los resúmenes y
los marca `HISTORICAL_UNVERIFIED`: no presupone que existan sus datasets ni que
se conozcan sus versiones o fechas.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -v v16/tests/
python -m v16.integrity.backfill_ledger reports/summary_idSeed_*.json
```

`v16.integrity.pubsub_durable.DurableInbox` persiste cada mensaje antes del
ack y permite recuperar trabajo tras el vencimiento de su lease. Es una API
independiente: no modifica ni sustituye el worker existente. Los handlers
deben ser idempotentes: una caída o un lease vencido puede causar reejecución.
La base debe residir en almacenamiento persistente; su pérdida o corrupción no
está cubierta por Pub/Sub después del ack. El espejo JSONL registra cambios del
ledger, no respalda los mensajes del inbox. La recuperación de eventos del
espejo requiere conservar SQLite y se ejecuta al abrir el ledger.

### Inferencia estadística V16.2

Las dependencias científicas aisladas de V16 se pueden instalar también con
`python -m pip install -r v16/requirements.txt`. El módulo
`v16.stats.inference` calcula estadísticos descriptivos,
percentiles por interpolación lineal e intervalos bootstrap percentiles para la
media con semilla reproducible. También calcula covarianza muestral,
correlaciones de Pearson y Spearman, tamaños de efecto Cohen y Cliff, y ajustes
de p-valores Holm y Benjamini-Hochberg. Incluye intervalo t de Student para la
media, pruebas de Welch y Mann-Whitney, detección IQR y Z modificado, KS con
distribución continua y parámetros fijados de antemano, ACF, Durbin-Watson y
una estimación conservadora de tamaño efectivo con corte en el primer lag no
positivo. Un MAD cero produce resultado Z indefinido, no cero outliers.

`factorial_analysis` requiere dos factores con todas las combinaciones y al
menos tres observaciones por celda. Comprueba los residuos con Shapiro-Wilk
(máximo 5.000, muestra reproducible por semilla) y homogeneidad de celdas con
Levene centrado en la mediana. Si no rechaza los supuestos, calcula ANOVA tipo
III con contrastes de suma y eta cuadrado parcial. Si los rechaza, usa
Kruskal-Wallis entre celdas: esta prueba **no descompone efectos ni evalúa la
interacción**. Superar los tests de supuestos no demuestra que se cumplan.
Todas las pruebas requieren muestras y diseño apropiados; el bootstrap supone
observaciones independientes e intercambiables y no aplica automáticamente el
tamaño efectivo ni corrige dependencia temporal. Consulta los supuestos y
limitaciones incluidos en cada resultado antes de interpretar una conclusión.

### Validación confirmatoria V16.3

`v16.validation.confirm_protocol` recibe escenarios exploratorios ya
clasificados por una métrica y dirección explícitas. Selecciona los tres
mejores, los tres peores y las posiciones 40–60% del ranking ordinal, añade
controles con `fault_mode=none` y aleatoriza el orden. El llamador debe aportar
**todas** las semillas históricas conocidas para evitar su reutilización. Cada
escenario y su control comparten semilla por repetición; las semillas de otras
repeticiones son distintas. Ampliar el plan conserva las ejecuciones previas.
Generar un plan no ejecuta campañas ni modifica datos.

`repetition_decision` evalúa el ancho relativo del intervalo t frente a
`epsilon`, con límites explícitos de repeticiones. La media cero o la varianza
observada cero no demuestran convergencia. Comprobar repetidamente intervalos
ordinarios es una **heurística de parada**, no garantiza cobertura secuencial.

`compare_paired` exige bloques predefinidos, condiciones coincidentes que
incluyan arquitectura y escenario, métrica y justificación de emparejamiento,
y semillas disjuntas entre fases. No infiere parejas desde resúmenes sin esos
datos. `promotion_decisions` ajusta los p-valores de la familia completa y
bloquea la promoción salvo que `p_adjusted < 0.05`, el efecto pareado sea
favorable y alcance el mínimo definido. Exige además que el llamador declare
evidencia de horizonte fijo: tras la parada adaptativa se necesita un holdout
independiente de tamaño prefijado para utilizar los p-valores t ordinarios.
Esta declaración y la validez de los bloques deben verificarse externamente;
el módulo no despliega ni promociona arquitecturas.

### Integridad de telemetría V16.4

`v16.telemetry.reconciler` lee JSONL o JSONL gzip en modo de solo lectura y
escribe un resumen JSON a stdout. Los registros existentes de `real_scale_runner`
y de benchmark se reportan por separado: sus campos `correlated` y
`trace_propagated` no son equivalentes y no prueban ingestión en el collector.
La reconciliación conserva los identificadores únicos en memoria; dimensiona
el proceso según el tamaño de los inventarios.

```bash
python -m v16.telemetry.reconciler datasets/campaign.jsonl.gz \
  --as-of 2026-01-01T00:01:00Z --window-seconds 30
```

Para reconciliar spans y logs se necesitan inventarios explícitos. Cada línea
debe identificar `record_type` (`expected` u `observed`), `signal` (`span` o
`log`), `event_id`, `trace_id` y `span_id` W3C no nulos, `project_id`,
`destination` y `event_time` con zona horaria. La observación incluye también
`observed_at`; ambos registros deben conservar el mismo `event_time`. El
esperado incluye `sampling_decision` (`KEEP`, `DROP` o `UNKNOWN`) y,
opcionalmente, `logging_strategy`. Por ejemplo:

```json
{"record_type":"expected","signal":"span","event_id":"e1","trace_id":"11111111111111111111111111111111","span_id":"2222222222222222","project_id":"p1","destination":"sink1","event_time":"2026-01-01T00:00:00Z","sampling_decision":"KEEP","logging_strategy":"hybrid_log_views"}
{"record_type":"observed","signal":"span","event_id":"e1","trace_id":"11111111111111111111111111111111","span_id":"2222222222222222","project_id":"p1","destination":"sink1","event_time":"2026-01-01T00:00:00Z","observed_at":"2026-01-01T00:00:03Z"}
```

Solo un `DROP` explícito no observado bajo inventarios completos se clasifica
como descarte intencional relativo a la evidencia; si aparece una observación,
se informa la contradicción. `partial_otel` por sí solo no acredita sampling.
Expectativas pendientes o de sampling desconocido no se clasifican como pérdida.
Las tasas de completitud, ausencia, enrutamiento
y aislamiento son `null` salvo que el operador declare `--inventory-complete`
tras verificar externamente que ambos inventarios están completos para el
alcance y el corte. Aun entonces, una expectativa ausente es **evidencia no
encontrada**, no prueba de pérdida física del collector. Las llegadas tardías
observadas antes de `--as-of` se cuentan por separado, no como ausentes.

Los duplicados de spans se identifican por proyecto, destino, trace y span;
los de logs, por proyecto, destino y `event_id`. El aislamiento entre proyectos
solo evalúa identidades presentes en el inventario esperado. La latencia
`observed_at - event_time` mide retraso observado, no confirma ingestión.
El resumen también acepta `collector_snapshot` con `collector_id`,
`observed_at`, `accepted_spans_total` y/o `utilization_rho`; `overhead_pair`
con `pair_id`, `matched_conditions`, `observed_at`, `baseline_latency_ms` e
`instrumented_latency_ms`; y `recovery` con `incident_id`,
`incident_started_at` y `recovered_at`. Sus resultados son `null` o vacíos
cuando falta evidencia. Los resets de contador entre snapshots que no causan
una disminución observable no pueden detectarse. Las condiciones pareadas y
los tiempos de recuperación son declaraciones del productor, no garantías.

### Comparación de arquitecturas V16.5

`v16.architectures.catalog` define las topologías de telemetría y modelos de
runtime solicitados como descriptores. Su presencia en el catálogo **no**
significa que estén implementados o desplegados.

`v16.architectures.comparator.compare_architectures` compara observaciones
reales de dos arquitecturas solo si coinciden `agents_count`, `concurrency`,
`target_rps`, `traffic_shape` y `fault_mode` en todas las corridas. Rechaza
campos ausentes, controles numéricos inválidos, texto vacío, IDs duplicados y
controles de texto declarados desconocidos, además de mezclas de arquitecturas.
Las métricas se solicitan explícitamente; si alguna
observación es `null`, informa la falta y no calcula una diferencia completa.
El resultado es descriptivo: no controla automáticamente semillas, entorno o
momento, y no demuestra significancia estadística ni causalidad.

### Escalabilidad y saturación V16.6

`v16.scalability.saturation.analyze_scale` recibe una serie de
`ScaleObservation` con `run_id` único y contexto común declarado
(`architecture_id`, `traffic_shape`, `fault_mode`). Distingue agentes
simulados, concurrencia configurada, peticiones concurrentes observadas,
instancias de contenedor y agentes reales; no infiere los tres últimos a partir
de `agents_count`. El throughput es `accepted / duration_s`, usando la duración
total medida de la corrida. Sin duración o aceptados, permanece `null`.

El resumen incluye latencias P50/P95/P99, CPU y memoria como fracciones de 0 a
1, ocupación de cola como `queue_depth / queue_capacity`, correlación y
recuperación solo cuando se aportan. Las medias de percentiles por corrida
**no** son percentiles combinados. Las réplicas con una medición faltante no
producen una media completa.

La eficiencia `T(N)/(N*T(1))` y los ajustes Amdahl y USL requieren una
medición positiva de throughput con un agente simulado; no extrapolan una
línea base inexistente. Los modelos necesitan al menos tres niveles para
Amdahl y cuatro para USL. El pico USL es **modelado**, no capacidad sostenible
medida. La capacidad sostenible observada solo se informa para corridas que el
productor etiquete explícitamente como sostenibles con criterios verificados.
El codo es una heurística opcional basada en el umbral de pendiente que provee
el usuario, no una prueba estadística.

Un contexto `UNKNOWN` o `UNOBSERVED` conserva las observaciones individuales,
pero bloquea agregados de réplicas, comparaciones entre escalas y modelos.
Los resúmenes históricos sin `fault_mode` no deben etiquetarse como `none` sin
evidencia adicional. Incluso con contexto completo, el módulo no comprueba
automáticamente todas las condiciones experimentales ni demuestra causalidad.

### Sensibilidad e incertidumbre V16.7

`v16.sensitivity.analyzer` implementa diferencias locales OAT, Monte Carlo y
estimadores Saltelli/Jansen de Sobol para los doce parámetros de `PARAMETERS`.
El llamador proporciona un modelo determinista vectorizado: recibe una matriz
NumPy con columnas en ese orden y devuelve un valor finito por fila. Debe
proporcionar límites para **todos** los parámetros y, para OAT, un baseline y
un `step_fraction`; no se rellenan observaciones ni parámetros desconocidos.

Los parámetros enteros se muestrean como uniformes discretos inclusivos; los
demás, como uniformes continuos independientes o valores fijos. El llamador
debe verificar unidades y que todas las combinaciones de los límites sean
factibles. Estas hipótesis no representan automáticamente distribuciones reales
ni dependencias entre parámetros. El resultado registra semilla, algoritmo y
versión de NumPy. El intervalo percentil del resultado Monte Carlo describe la
distribución simulada, no es un intervalo de confianza para la media.

Los índices Sobol no se recortan a `[0,1]`: por error de muestreo pueden
salirse de ese intervalo. Se recomienda comprobar convergencia con más muestras
y semillas; un modelo de varianza cero no permite calcularlos. Los resultados
son análisis del modelo proporcionado, no mediciones reales de infraestructura.

### Optimización multiobjetivo V16.8

`v16.optimization.pareto` compara candidatos con los mismos cinco controles de
carga de V16.5. Cada `Measurement` requiere un `run_id` y valores observados;
si falta alguna métrica, el candidato queda fuera del frente y se informa qué
campo falta. El frente usa medias por corrida y minimiza latencia P95, costo
USD, brecha de correlación, CPU, memoria y duración de despliegue; maximiza
throughput y `accepted / requests`. CPU y memoria son fracciones entre 0 y 1.

La brecha `1 - correlation_rate` es un **proxy**, no una medición confirmada de
pérdida de telemetría. La disponibilidad es la media de la razón de aceptadas
por corrida, no uptime; la media de P95 tampoco es un P95 combinado. Costos,
intervalos de medición y condiciones adicionales deben ser comparables y
verificarse externamente.

Los SLO configurables son límites superiores para objetivos minimizados e
inferiores para maximizados; sin SLO el resultado se etiqueta no restringido.
La robustez usa los percentiles adversos 95/5 de medias bootstrap, con al menos
dos réplicas independientes por candidato. Es una evaluación por coordenada,
no una garantía simultánea ni una prueba de significancia. Los candidatos
sin réplicas suficientes se excluyen explícitamente del frente robusto.
Los pesos escalares son opcionales y solo se aceptan con `weight_rationale` y
un peso explícito por objetivo. Las puntuaciones usan normalización min-max
entre candidatos factibles; dependen del conjunto comparado y no sustituyen al
frente de Pareto.

### Perfil de despliegue V16.9

`v16.profiler.deploy_dag` analiza tiempos registrados de las 13 etapas
definidas en `STAGES`. Para cada ejecución requiere un JSONL o JSONL gzip con
una fila por etapa: `execution_id`, `stage`, `started_at`, `finished_at`,
`source_ref` y `context` con `pipeline_id`, `environment` y `architecture_id`.
Los tiempos deben tener zona horaria y proceder de relojes sincronizados. Se
rechazan etapas ausentes, repetidas o incompatibles con las dependencias.

El usuario aporta además un JSON con las 13 etapas como claves y una lista de
predecesoras por etapa; el módulo no inventa un DAG para el pipeline:

```bash
python -m v16.profiler.deploy_dag reports/v16/timings.jsonl \
  --dependencies reports/v16/dependencies.json --evidence-kind measured
```

El informe incluye SHA-256 de los archivos leídos, ruta crítica, número de rutas
empatadas, holguras y duración por etapa, además de variabilidad entre
ejecuciones con contexto idéntico. `source_ref` y `evidence_kind` son
declaraciones del usuario: el hash demuestra qué archivo se analizó, no su
autenticidad. Los datos de prueba deben etiquetarse `synthetic_test`.

La ganancia de paralelización compara una ejecución **hipotética serial** con
el tiempo ideal según el DAG y las duraciones aportadas; no es una ganancia
medida ni necesariamente alcanzable. La lista de etapas críticas por duración
no atribuye causas. Dependencias, contexto y evidencia deben verificarse
externamente.

### Resiliencia V16.10

`v16.chaos.scenarios` cataloga los doce escenarios autorizados y ofrece
validación y análisis de evidencias **sin ejecutar, programar ni desplegar
fallos**. Tanto el plan como el análisis y el resumen requieren que la
variable de proceso `ENVIRONMENT` y el proyecto declarado sean exactamente
`t-mobile-geap-sbox`. Esta comprobación no verifica por sí sola el proyecto de
ningún recurso ni sustituye IAM o autorización para intervenciones reales.

`analyze_impact` exige IDs de ejecución e incidente y ventanas cronológicas
`baseline` y `fault`, con `recovery` opcional y referencias a sus fuentes.
Calcula cambios de aceptación y P95 solo con datos presentes. La aceptación
no es uptime y una diferencia no demuestra causalidad. Para spans y logs
puede recibir informes de V16.4 vinculados a cada ventana; rechaza conteos
inconsistentes y mantiene `null` si el inventario no está completo o la
ventana no ha cerrado. Las ausencias reconciliadas no prueban pérdida física.

Una recuperación requiere `RecoveryEvidence` con tiempo, criterio y fuente
explícitos; la mera transición a la fase de recuperación no demuestra que el
servicio se recuperó. `summarize_recoveries` calcula MTTR solo sobre incidentes
con recuperación observada y cuenta por separado los no observados; sus
criterios, intervalos y fuentes deben verificarse externamente.

### ADR y trazabilidad V16.11

`v16.governance.adr_manager.ADRManager` guarda revisiones inmutables de cada
ADR en `v16/state/governance.sqlite3`. Exige los 19 campos de `ADR_FIELDS` y
relaciona requisito, arquitectura, experimento, SHA-256 del dataset, análisis,
evidencia, decisión y referencia de revisión mediante `TraceabilityLink`.
Los borradores pueden tener requisitos sin vínculo; quedan identificados en
`unlinked_requirements_for_selected_architecture`.

Para registrar `APPROVED` se requiere `review_status=REVIEWED`, cobertura de
todos los requisitos de la arquitectura seleccionada, referencias de revisión
y registro de todas las alternativas rechazadas. Estos controles comprueban la
estructura de lo **declarado**, no autentican personas ni constituyen una
aprobación real. Los demás estados admitidos están definidos en
`REVIEW_STATUSES` y `APPROVAL_STATUSES`.

`save(..., expected_revision=N)` bloquea actualizaciones obsoletas; `get` y
`history` verifican la cadena de hashes antes de devolver revisiones. Esa
cadena no es una firma ni resiste por sí sola la reescritura completa de la
base. `render_json` y `render_markdown` devuelven el contenido para exportar
explícitamente bajo `reports/v16/`.

`verify_experiment_link` consulta el ledger en modo de solo lectura y compara
un experimento completado y su arquitectura con el hash de un dataset local.
No verifica la autenticidad del requisito, análisis, evidencia o revisión;
esas referencias deben comprobarse por separado. `verify_local_artifact` verifica
bytes, no el origen ni el significado de un archivo.

### Registro de requisitos y riesgos V16.13

`v16.governance.registry.Registry` comparte la base versionada de V16.11.
Registra requisitos técnicos, SLO, restricciones IAM, supuestos, riesgos,
criterios de aceptación y preguntas de discovery con estado `CONFIRMED`,
`PROPOSED` o `PENDING_VALIDATION`. Las referencias entre entradas fijan un ID
y una revisión existentes; no se modifican revisiones anteriores.

Una entrada `CONFIRMED` exige referencias de evidencia con SHA-256 declarado.
Un SLO confirmado debe incluir `metric`, `operator` (`LT`, `LTE`, `GT` o
`GTE`), `threshold`, `unit` y `window`. Un riesgo confirmado necesita
`FMEA` con severidad, ocurrencia y detección dentro de la escala explícitamente
declarada; su RPN es el producto de las tres. Las entradas pendientes pueden
conservar datos faltantes, identificados en `missing_fields`, sin inventar
valores. `render_json` y `render_markdown` permiten exportar revisiones.

`verify_registry_evidence` compara los bytes locales con un hash registrado.
Para verificar **un vínculo** completo, `verify_traceability_chain` requiere
la revisión fijada del requisito, el ledger, el dataset y documentos JSON de
análisis, evidencia y revisión con sus hashes fijados en `TraceabilityLink`.
Los documentos contienen respectivamente:

- Análisis: `analysis_ref`, `experiment_id`, `dataset_sha256`.
- Evidencia: `evidence_ref`, `statistical_analysis_ref`, `decision_id`.
- Revisión: `peer_review_ref`, `decision_id`, `evidence_ref`,
  `review_status=REVIEWED`, `reviewer`.

El resultado identifica otros vínculos no verificados y requisitos sin enlace.
`verify_adr_traceability` exige que todos los requisitos seleccionados estén
enlazados y verifica todos los vínculos declarados con sus respectivos
artefactos; no omite los vínculos de alternativas.
Comprueba estructura y contenido, no autentica fuentes ni revisores, ni valida
la corrección científica o la evidencia que respalda el requisito.
