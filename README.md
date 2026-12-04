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

## Ejecutar las pruebas

Con el entorno virtual activado:

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests
```