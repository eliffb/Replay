"""Turn telemetry on for one process.

It is on only if OTEL_EXPORTER_OTLP_ENDPOINT is set. The SDK reads that and
the other standard OTEL_* variables itself.
"""

import os
import socket

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from replay.settings import env

_enabled = False


def setup_telemetry(service: str) -> bool:
    """Send this process's spans and metrics to a collector. True if on.

    Both providers flush on normal exit; a killed process loses what it had
    not sent yet.
    """
    global _enabled
    if _enabled or not env("OTEL_EXPORTER_OTLP_ENDPOINT", ""):
        return _enabled
    # The instance id keeps two workers' counters apart.
    resource = Resource.create(
        {
            "service.name": service,
            "service.instance.id": f"{socket.gethostname()}-{os.getpid()}",
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(
        MeterProvider(
            resource=resource,
            metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())],
        )
    )
    _enabled = True
    return True
