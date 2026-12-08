"""Traces and metrics (ADR-008).

The rest of the code uses only the OpenTelemetry API, which does nothing until
`setup_telemetry` installs the SDK. Spans and metrics carry names, ids and
numbers: never prompts, arguments, results or error messages.
"""
