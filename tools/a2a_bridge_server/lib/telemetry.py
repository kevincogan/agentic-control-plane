"""
OpenTelemetry instrumentation for the A2A Bridge Server.

Provides tracing for:
- HTTP requests (via Starlette instrumentation)
- A2A agent calls
- MCP tool invocations

Filters out noisy low-level spans from the A2A SDK to improve trace quality.
"""

import os
import logging
from contextlib import contextmanager
from typing import Optional

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult, SpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.semconv.resource import ResourceAttributes

logger = logging.getLogger(__name__)

# Custom attribute names for A2A operations
A2A_AGENT_NAME = "a2a.agent.name"
A2A_AGENT_URL = "a2a.agent.url"
A2A_OPERATION = "a2a.operation"
A2A_SKILL_NAME = "a2a.skill.name"
A2A_MESSAGE_ID = "a2a.message.id"

# MCP attributes
MCP_TOOL_NAME = "mcp.tool.name"
MCP_TOOL_NAMESPACE = "mcp.tool.namespace"

# Patterns to filter out noisy A2A SDK spans
NOISY_SPAN_PATTERNS = [
    "a2a.server.events.event_queue",
    "a2a.server.events.in_memory",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._validate",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._register",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._setup",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._send_push",
    "a2a.client",  # Filter low-level client spans
]

_tracer: Optional[trace.Tracer] = None
_initialized = False


class FilteringSpanExporter(SpanExporter):
    """
    A span exporter wrapper that filters out noisy/low-value spans.
    
    This reduces trace clutter from A2A SDK auto-instrumentation while
    preserving meaningful high-level spans.
    """
    
    def __init__(self, wrapped_exporter: SpanExporter):
        self._wrapped = wrapped_exporter
    
    def export(self, spans):
        filtered_spans = []
        for span in spans:
            span_name = span.name
            is_noisy = any(pattern in span_name for pattern in NOISY_SPAN_PATTERNS)
            if not is_noisy:
                filtered_spans.append(span)
        
        if filtered_spans:
            return self._wrapped.export(filtered_spans)
        return SpanExportResult.SUCCESS
    
    def shutdown(self):
        return self._wrapped.shutdown()
    
    def force_flush(self, timeout_millis: int = 30000):
        return self._wrapped.force_flush(timeout_millis)


def init_telemetry(
    service_name: str = "a2a-bridge",
    service_version: str = "0.1.0",
) -> trace.Tracer:
    """
    Initialize OpenTelemetry with OTLP exporter, Starlette instrumentation, and span filtering.
    
    Reads OTEL_EXPORTER_OTLP_ENDPOINT from environment for the collector endpoint.
    If not set, telemetry is disabled (no-op tracer).
    
    Args:
        service_name: Name of the service for resource attributes
        service_version: Version of the service
        
    Returns:
        Configured tracer instance
    """
    global _tracer, _initialized
    
    if _initialized:
        return _tracer
    
    otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    
    if not otlp_endpoint:
        logger.info("OTEL_EXPORTER_OTLP_ENDPOINT not set, telemetry disabled")
        _tracer = trace.get_tracer(service_name)
        _initialized = True
        return _tracer
    
    logger.info(f"Initializing OpenTelemetry with endpoint: {otlp_endpoint}")
    
    # Create resource with service information
    resource = Resource.create({
        ResourceAttributes.SERVICE_NAME: service_name,
        ResourceAttributes.SERVICE_VERSION: service_version,
        "deployment.environment": os.getenv("DEPLOYMENT_ENV", "development"),
    })
    
    # Create tracer provider
    provider = TracerProvider(resource=resource)
    
    # Configure OTLP exporter with filtering
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        
        base_exporter = OTLPSpanExporter(
            endpoint=otlp_endpoint,
            insecure=True,
        )
        filtering_exporter = FilteringSpanExporter(base_exporter)
        provider.add_span_processor(BatchSpanProcessor(filtering_exporter))
        logger.info(f"OTLP exporter configured for {otlp_endpoint} (with span filtering)")
    except Exception as e:
        logger.warning(f"Failed to configure OTLP exporter: {e}")
    
    # Set the global tracer provider
    trace.set_tracer_provider(provider)
    
    _tracer = trace.get_tracer(service_name, service_version)
    _initialized = True
    
    logger.info("Telemetry initialized")
    return _tracer


def get_tracer() -> trace.Tracer:
    """Get the initialized tracer, or initialize with defaults."""
    global _tracer
    if _tracer is None:
        return init_telemetry()
    return _tracer


def instrument_starlette(app):
    """
    Instrument a Starlette application for automatic HTTP tracing.
    
    Args:
        app: The Starlette application to instrument
    """
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    
    try:
        from opentelemetry.instrumentation.starlette import StarletteInstrumentor
        StarletteInstrumentor.instrument_app(app)
        logger.info("Starlette instrumentation enabled")
    except Exception as e:
        logger.warning(f"Failed to instrument Starlette: {e}")


@contextmanager
def trace_a2a_call(
    operation: str,
    agent_name: Optional[str] = None,
    agent_url: Optional[str] = None,
):
    """
    Context manager for tracing A2A agent calls.
    
    Args:
        operation: The operation type (e.g., "send_message", "discover")
        agent_name: Name of the target agent
        agent_url: URL of the target agent
        
    Yields:
        The span for additional attribute setting
    """
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"a2a.{operation}",
        kind=trace.SpanKind.CLIENT,
    ) as span:
        span.set_attribute(A2A_OPERATION, operation)
        
        if agent_name:
            span.set_attribute(A2A_AGENT_NAME, agent_name)
        if agent_url:
            span.set_attribute(A2A_AGENT_URL, agent_url)
        
        yield span


@contextmanager
def trace_mcp_tool(
    tool_name: str,
    namespace: Optional[str] = None,
):
    """
    Context manager for tracing MCP tool invocations.
    
    Args:
        tool_name: Name of the MCP tool being invoked
        namespace: Kubernetes namespace context
        
    Yields:
        The span for additional attribute setting
    """
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"mcp.tool.{tool_name}",
        kind=trace.SpanKind.INTERNAL,
    ) as span:
        span.set_attribute(MCP_TOOL_NAME, tool_name)
        
        if namespace:
            span.set_attribute(MCP_TOOL_NAMESPACE, namespace)
        
        yield span


def record_error(span: trace.Span, error: Exception):
    """Record an error on a span."""
    span.set_status(trace.Status(trace.StatusCode.ERROR, str(error)))
    span.record_exception(error)

