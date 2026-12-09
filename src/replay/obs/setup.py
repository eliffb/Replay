"""Turn telemetry on for one process.

It is on only if OTEL_EXPORTER_OTLP_ENDPOINT is set. The SDK reads that and
the other standard OTEL_* variables itself.

If nothing listens at that address (the collector was not started), telemetry
stays off and one line says so. Without this check the exporters retry for
about a minute and print an error per attempt, and the process takes seconds
to exit.
"""

import logging
import os
import socket
from urllib.parse import urlparse

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from replay.settings import env

logger = logging.getLogger(__name__)

_enabled = False
# Seconds an export may take, unless OTEL_EXPORTER_OTLP_TIMEOUT says otherwise:
# the SDK's own default (10 s, retried) makes a process that lost its collector
# slow to stop.
_DEFAULT_EXPORT_TIMEOUT = "5"


def collector_reachable(endpoint: str, timeout: float = 0.5) -> bool:
    """Can a connection be opened to the collector's host and port?"""
    url = urlparse(endpoint if "//" in endpoint else f"//{endpoint}")
    host = url.hostname or "localhost"
    port = url.port or (443 if url.scheme == "https" else 4318)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def setup_telemetry(service: str) -> bool:
    """Send this process's spans and metrics to a collector. True if on.

    Both providers flush on normal exit; a killed process loses what it had
    not sent yet.
    """
    global _enabled
    endpoint = env("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    if _enabled or not endpoint:
        return _enabled
    if not collector_reachable(endpoint):
        logger.warning(
            "Telemetry is off: nothing listens at %s. Start the collector "
            "(docker compose --profile obs up -d) or empty "
            "OTEL_EXPORTER_OTLP_ENDPOINT.",
            endpoint,
        )
        return False
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TIMEOUT", _DEFAULT_EXPORT_TIMEOUT)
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
