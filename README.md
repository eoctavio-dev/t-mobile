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
