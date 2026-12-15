#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time

from google.cloud import pubsub_v1

PROJECT_ID = os.getenv("PROJECT_ID", "t-mobile-geap-sbox")
SUBSCRIPTION_ID = os.getenv("SUBSCRIPTION_ID", "geap-matrix-worker")
AGENT_URL = os.getenv(
    "AGENT_URL", "https://agent-observability-service-h7ncf5hbzq-uc.a.run.app"
)
GCS_BUCKET = os.getenv("GCS_BUCKET", "gs://t-mobile-geap-sbox-datasets")


def process_message(payload_raw: str) -> None:
    try:
        cfg = json.loads(payload_raw)
    except json.JSONDecodeError:
        cfg = {}

    run_mode = cfg.get("run_mode", "full_pipeline_15k")
    run_tag = cfg.get("run_tag", f"{run_mode}_{int(time.time())}")
    base_run_tag = cfg.get("base_run_tag", "")

    env = os.environ.copy()
    env["AGENT_URL"] = AGENT_URL
    env["GCS_BUCKET"] = GCS_BUCKET
    env["RUN_MODE"] = run_mode
    env["RUN_TAG"] = run_tag
    if base_run_tag:
        env["BASE_RUN_TAG"] = base_run_tag

    print(
        f"\n=== [Pub/Sub Worker] Iniciando pipeline: run_mode={run_mode}, run_tag={run_tag} ===",
        flush=True,
    )
    res = subprocess.run(["./scripts/job_entrypoint.sh"], env=env, check=False)
    print(
        f"=== [Pub/Sub Worker] Finalizado {run_tag} con exit_code={res.returncode} ===\n",
        flush=True,
    )


def main() -> None:
    subscriber = pubsub_v1.SubscriberClient()
    sub_path = subscriber.subscription_path(PROJECT_ID, SUBSCRIPTION_ID)
    print(f"Escuchando mensajes en {sub_path} ...", flush=True)

    while True:
        try:
            response = subscriber.pull(
                request={"subscription": sub_path, "max_messages": 1},
                timeout=30.0,
            )
        except Exception as exc:  # noqa: BLE001
            if "DeadlineExceeded" not in type(exc).__name__ and "504" not in str(exc):
                print(f"Aviso en pull: {exc}", file=sys.stderr, flush=True)
            time.sleep(2)
            continue

        if not response.received_messages:
            continue

        for msg in response.received_messages:
            data = msg.message.data.decode("utf-8", errors="replace")
            print(f"Mensaje recibido [{msg.message.message_id}]: {data}", flush=True)
            subscriber.acknowledge(
                request={"subscription": sub_path, "ack_ids": [msg.ack_id]}
            )
            process_message(data)


if __name__ == "__main__":
    main()
