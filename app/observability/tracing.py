"""OpenTelemetry tracing configuration enforcing NO_CONTENT PII hygiene."""

from __future__ import annotations

import logging
import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter

from app.version import APP_NAME, APP_VERSION

_LOGGER = logging.getLogger("milewise.tracing")


def enforce_no_content_capture_env() -> None:
  """Ensure ADK and OTel GenAI instrumentation never record prompt/response content."""
  os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "NO_CONTENT"
  os.environ["ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"] = "false"


def configure_tracing(
    *,
    exporter: SpanExporter | None = None,
    enable_cloud_trace: bool = False,
    project_id: str | None = None,
) -> TracerProvider:
  """Configure TracerProvider cleanly for CI InMemorySpanExporter or Cloud Trace OTLP."""
  enforce_no_content_capture_env()
  current = trace.get_tracer_provider()
  if isinstance(current, TracerProvider):
    provider = current
  else:
    attrs: dict[str, str] = {"service.name": APP_NAME, "service.version": APP_VERSION}
    if project_id:
      attrs["gcp.project_id"] = project_id
    resource = Resource.create(attrs)
    provider = TracerProvider(resource=resource)
    trace.set_tracer_provider(provider)

  if exporter is not None:
    provider.add_span_processor(SimpleSpanProcessor(exporter))
  elif enable_cloud_trace:
    try:
      import google.auth
      from google.auth.transport.requests import AuthorizedSession
      from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
          OTLPSpanExporter,
      )

      creds, _ = google.auth.default(
          scopes=["https://www.googleapis.com/auth/cloud-platform"]
      )
      endpoint = os.getenv(
          "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
          "https://telemetry.googleapis.com/v1/traces",
      )
      session = AuthorizedSession(creds)
      provider.add_span_processor(
          BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, session=session))
      )
    except Exception as exc:
      _LOGGER.warning("Skipping Cloud OTLP trace exporter init (%s).", type(exc).__name__)

  return provider


def get_tracer() -> trace.Tracer:
  """Return MileWise OpenTelemetry tracer."""
  return trace.get_tracer(APP_NAME, APP_VERSION)
