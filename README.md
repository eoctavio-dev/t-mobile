# Laboratorio de agentes

Primera etapa del laboratorio de gobernanza y observabilidad para agentes:
una aplicación FastAPI con un endpoint de salud.

## Requisitos

- Python 3.11

## Preparación

Desde la raíz del proyecto:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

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
| `make coverage`     | Ejecuta las pruebas con cobertura de ramas; falla si el total es menor a 90 %. |
| `make lint`         | Valida el código con `ruff check .`.                                           |
| `make format-check` | Valida el formato con `ruff format --check .` sin modificar archivos.          |
| `make verify`       | Ejecuta en secuencia `lint`, `format-check`, `test` y `coverage`.              |

El workflow [CI](.github/workflows/ci.yml) ejecuta `make install` y
`make verify` en cada pull request y push hacia `main`. El job final
`ci-success` solo pasa si todos los jobs del pipeline terminan en success; la
protección de la rama `main` exige ese check, por lo que no se puede hacer
merge si el pipeline falla.

## Ejecutar las pruebas

Con el entorno virtual activado:

```bash
make install
make test
```
