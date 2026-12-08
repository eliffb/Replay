import os

# A developer's .env may point at a collector; tests must not send to it.
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""
