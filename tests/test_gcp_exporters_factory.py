import io
import json
import logging
import os
import sys
import unittest
from typing import ClassVar
from unittest import mock

import httpx
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import logging_gcp, metrics, settings, telemetry
from app.main import app


class FakeTraceExporter(SpanExporter):
    instances: ClassVar[list["FakeTraceExporter"]] = []

    def __init__(self, project_id: str | None = None) -> None:
        self.project_id = project_id
        FakeTraceExporter.instances.append(self)

    def export(self, spans: object) -> SpanExportResult:
        return SpanExportResult.SUCCESS


class FakeMonitoringExporter(MetricExporter):
    instances: ClassVar[list["FakeMonitoringExporter"]] = []

    def __init__(self, project_id: str | None = None) -> None:
        super().__init__()
        self.project_id = project_id
        FakeMonitoringExporter.instances.append(self)

    def export(self, metrics_data: object, timeout_millis: float = 10_000, **_: object):
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **_: object) -> None:
        return None


class FakeDetector:
    def __init__(self, raise_on_error: bool = False) -> None:
        pass

    def detect(self) -> Resource:
        return Resource({"cloud.provider": "gcp"})


def readers_of(provider: MeterProvider) -> list:
    return list(provider._measurement_consumer._reader_storages)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_overrides(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(settings.telemetry_backend(), "memory")
            self.assertTrue(settings.enable_cloud_trace())
            self.assertFalse(settings.enable_cloud_monitoring())
            self.assertEqual(settings.otel_service_name(), "agent-observability-lab")
            self.assertEqual(settings.gcp_project_id(), "lab")
        env = {"TELEMETRY_BACKEND": " GCP ", "GCP_PROJECT_ID": "p1"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(settings.telemetry_backend(), "gcp")
            self.assertEqual(settings.gcp_project_id(), "p1")

    def test_invalid_cloud_trace_flag_fails_explicitly(self) -> None:
        with (
            mock.patch.dict(os.environ, {"ENABLE_CLOUD_TRACE": "maybe"}),
            self.assertRaisesRegex(ValueError, "ENABLE_CLOUD_TRACE"),
        ):
            settings.enable_cloud_trace()

    def test_invalid_cloud_monitoring_flag_fails_explicitly(self) -> None:
        with (
            mock.patch.dict(os.environ, {"ENABLE_CLOUD_MONITORING": "maybe"}),
            self.assertRaisesRegex(ValueError, "ENABLE_CLOUD_MONITORING"),
        ):
            settings.enable_cloud_monitoring()

    def test_invalid_collector_flag_fails_explicitly(self) -> None:
        with (
            mock.patch.dict(os.environ, {"ENABLE_OTEL_COLLECTOR": "maybe"}),
            self.assertRaisesRegex(ValueError, "ENABLE_OTEL_COLLECTOR"),
        ):
            settings.enable_otel_collector()


class TracerFactoryTests(unittest.TestCase):
    def test_broken_strategy_is_not_exported(self) -> None:
        provider, exporter = telemetry.build_tracer_provider("memory", "p", "svc")
        provider.shutdown()
        provider = telemetry.TracerProvider()
        exporter = InMemorySpanExporter()
        provider.add_span_processor(telemetry.StrategyBatchSpanProcessor(exporter))
        with provider.get_tracer("test").start_as_current_span("broken") as span:
            span.set_attribute("otel.strategy", "broken_otel")
        with provider.get_tracer("test").start_as_current_span("partial") as span:
            span.set_attribute("otel.strategy", "partial_otel")
        provider.force_flush()
        provider.shutdown()
        self.assertEqual(
            [span.name for span in exporter.get_finished_spans()], ["partial"]
        )

    def test_collector_exports_spans_to_configured_http_endpoint(self) -> None:
        for endpoint in (None, "http://localhost:9000/v1/traces"):
            env = {"ENABLE_OTEL_COLLECTOR": "true", "ENABLE_CLOUD_TRACE": "false"}
            if endpoint:
                env["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
            with (
                self.subTest(endpoint=endpoint),
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch(
                    "opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter",
                    return_value=FakeTraceExporter(),
                ) as exporter,
            ):
                provider, _ = telemetry.build_tracer_provider("gcp", "p", "svc")
                with provider.get_tracer("test").start_as_current_span("test"):
                    pass
                provider.force_flush()
                provider.shutdown()
                exporter.assert_called_once_with(
                    endpoint=endpoint or "http://127.0.0.1:4318/v1/traces"
                )

    def test_gcp_cloud_trace_can_be_disabled(self) -> None:
        with (
            mock.patch.dict(os.environ, {"ENABLE_CLOUD_TRACE": "false"}),
            mock.patch(
                "opentelemetry.exporter.cloud_trace.CloudTraceSpanExporter"
            ) as cloud_exporter,
            self.assertLogs(telemetry.fallback_logger, level="WARNING") as captured,
        ):
            provider, exporter = telemetry.build_tracer_provider("gcp", "p", "svc")
        self.addCleanup(provider.shutdown)
        processor = provider._active_span_processor._span_processors[0]
        self.assertIs(processor.span_exporter, exporter)
        with provider.get_tracer("test").start_as_current_span("sandbox"):
            pass
        self.assertEqual(exporter.get_finished_spans()[0].name, "sandbox")
        cloud_exporter.assert_not_called()
        self.assertIn("disabled", captured.output[0])

    def test_memory_backend_uses_in_memory_exporter(self) -> None:
        provider, exporter = telemetry.build_tracer_provider("memory", "p", "svc")
        processors = provider._active_span_processor._span_processors
        self.assertIsInstance(exporter, InMemorySpanExporter)
        self.assertIsInstance(processors[0], SimpleSpanProcessor)
        self.assertIs(processors[0].span_exporter, exporter)

    def test_gcp_backend_uses_cloud_trace_with_project_id(self) -> None:
        FakeTraceExporter.instances.clear()
        with (
            mock.patch(
                "opentelemetry.exporter.cloud_trace.CloudTraceSpanExporter",
                FakeTraceExporter,
            ),
            mock.patch(
                "opentelemetry.resourcedetector.gcp_resource_detector."
                "GoogleCloudResourceDetector",
                FakeDetector,
            ),
        ):
            provider, _ = telemetry.build_tracer_provider("gcp", "my-proj", "svc")
        self.addCleanup(provider.shutdown)
        processor = provider._active_span_processor._span_processors[0]
        self.assertIsInstance(processor, BatchSpanProcessor)
        self.assertEqual(FakeTraceExporter.instances[0].project_id, "my-proj")
        self.assertEqual(provider.resource.attributes["cloud.provider"], "gcp")
        self.assertEqual(provider.resource.attributes["service.name"], "svc")

    def test_gcp_without_credentials_falls_back_to_memory(self) -> None:
        with (
            mock.patch(
                "opentelemetry.exporter.cloud_trace.CloudTraceSpanExporter",
                side_effect=RuntimeError("no ADC"),
            ),
            self.assertLogs(telemetry.fallback_logger, level="WARNING") as captured,
        ):
            provider, exporter = telemetry.build_tracer_provider("gcp", "p", "svc")
        processor = provider._active_span_processor._span_processors[0]
        self.assertIs(processor.span_exporter, exporter)
        self.assertIn("falling back", captured.output[0])


class MeterFactoryTests(unittest.TestCase):
    def test_memory_backend_has_only_the_in_memory_reader(self) -> None:
        reader = metrics.InMemoryMetricReader()
        provider = metrics.build_meter_provider("memory", "p", reader)
        self.assertEqual(readers_of(provider), [reader])

    def test_gcp_backend_adds_periodic_cloud_monitoring_reader(self) -> None:
        FakeMonitoringExporter.instances.clear()
        reader = metrics.InMemoryMetricReader()
        with (
            mock.patch.dict(
                os.environ,
                {"ENABLE_CLOUD_MONITORING": "true", "ENABLE_CLOUD_TRACE": "false"},
            ),
            mock.patch(
                "opentelemetry.exporter.cloud_monitoring.CloudMonitoringMetricsExporter",
                FakeMonitoringExporter,
            ),
        ):
            provider = metrics.build_meter_provider("gcp", "my-proj", reader)
        self.addCleanup(provider.shutdown)
        readers = readers_of(provider)
        self.assertIsInstance(provider, MeterProvider)
        self.assertEqual(len(readers), 2)
        self.assertIn(reader, readers)
        self.assertTrue(
            any(isinstance(r, PeriodicExportingMetricReader) for r in readers)
        )
        self.assertEqual(FakeMonitoringExporter.instances[0].project_id, "my-proj")

    def test_gcp_without_credentials_falls_back_to_memory(self) -> None:
        reader = metrics.InMemoryMetricReader()
        with (
            mock.patch.dict(os.environ, {"ENABLE_CLOUD_MONITORING": "true"}),
            mock.patch(
                "opentelemetry.exporter.cloud_monitoring."
                "CloudMonitoringMetricsExporter",
                side_effect=RuntimeError("no ADC"),
            ),
            self.assertLogs(metrics.logger, level="WARNING"),
        ):
            provider = metrics.build_meter_provider("gcp", "p", reader)
        self.assertEqual(readers_of(provider), [reader])

    def test_gcp_monitoring_disabled_by_default_and_explicitly(self) -> None:
        for value in (None, "false"):
            with (
                self.subTest(value=value),
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch(
                    "opentelemetry.exporter.cloud_monitoring.CloudMonitoringMetricsExporter"
                ) as exporter,
            ):
                if value is not None:
                    os.environ["ENABLE_CLOUD_MONITORING"] = value
                reader = metrics.InMemoryMetricReader()
                provider = metrics.build_meter_provider("gcp", "p", reader)
                self.addCleanup(provider.shutdown)
                self.assertEqual(readers_of(provider), [reader])
                exporter.assert_not_called()


class CloudLoggingFormatTests(unittest.IsolatedAsyncioTestCase):
    def test_handler_targets_stdout_and_wraps_plain_messages(self) -> None:
        handler = logging_gcp.build_handler()
        self.assertIs(handler.stream, sys.stdout)
        record = logging.LogRecord("n", logging.WARNING, "", 0, "plain", None, None)
        payload = json.loads(handler.format(record))
        self.assertEqual(payload, {"message": "plain", "severity": "WARNING"})
        custom = logging.LogRecord("n", 5, "", 0, "x", None, None)
        self.assertEqual(json.loads(handler.format(custom))["severity"], "INFO")
        as_list = logging.LogRecord("n", logging.INFO, "", 0, "[1]", None, None)
        self.assertEqual(json.loads(handler.format(as_list))["message"], "[1]")

    async def test_structured_line_matches_cloud_logging_schema_without_pii(
        self,
    ) -> None:
        metrics.configure()
        buffer = io.StringIO()
        prompt = "refund for jane.doe@example.com ssn 123-45-6789 call 555-123-4567"
        with (
            mock.patch.dict(os.environ, {"GCP_PROJECT_ID": "my-proj"}),
            mock.patch.object(
                telemetry.mcp_logger, "handlers", [logging_gcp.build_handler(buffer)]
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t"
            ) as client:
                response = await client.post(
                    "/agentes/agent-payments-0001/invoke",
                    json={"prompt": prompt},
                    headers={
                        "X-Logging-Strategy": "hybrid_log_views",
                        "X-Otel-Strategy": "w3c_full_otel",
                    },
                )
        debug = response.json()["telemetry_debug"]
        output = buffer.getvalue()
        lines = [json.loads(line) for line in output.splitlines()]
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            self.assertIn(line["severity"], {"INFO", "WARNING", "ERROR"})
            self.assertTrue(line["message"])
            self.assertRegex(
                line["logging.googleapis.com/trace"],
                r"^projects/my-proj/traces/[0-9a-f]{32}$",
            )
            self.assertRegex(line["logging.googleapis.com/spanId"], r"^[0-9a-f]{16}$")
            self.assertIs(line["logging.googleapis.com/trace_sampled"], True)
            self.assertEqual(line["project_id"], "my-proj")
            self.assertEqual(line["logging_strategy"], "hybrid_log_views")
            self.assertEqual(line["otel_strategy"], "w3c_full_otel")
            self.assertIn("mcp_had_spike", line)
            self.assertEqual(line["team_id"], "team-payments")
        last = lines[-1]
        self.assertEqual(last["logging.googleapis.com/spanId"], debug["span_id"])
        self.assertTrue(
            last["logging.googleapis.com/trace"].endswith(debug["trace_id"])
        )
        for secret in ("jane.doe@example.com", "123-45-6789", "555-123-4567"):
            self.assertNotIn(secret, output)

    def test_emit_log_maps_severity_to_log_level(self) -> None:
        buffer = io.StringIO()
        with mock.patch.object(
            telemetry.mcp_logger, "handlers", [logging_gcp.build_handler(buffer)]
        ):
            telemetry.emit_log({"severity": "ERROR", "message": "boom"})
            telemetry.emit_log({"severity": "bogus", "message": "odd"})
        severities = [json.loads(x)["severity"] for x in buffer.getvalue().splitlines()]
        self.assertEqual(severities, ["ERROR", "bogus"])
