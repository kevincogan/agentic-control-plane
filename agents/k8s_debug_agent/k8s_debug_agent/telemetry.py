"""
OpenTelemetry instrumentation for the Kubernetes Debug Agent.

Follows the OpenTelemetry Semantic Conventions for Generative AI:
https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-events/
"""

import os
import logging
from contextlib import contextmanager
from typing import Optional, Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult, SpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.semconv.resource import ResourceAttributes

logger = logging.getLogger(__name__)

# Gen AI Semantic Convention attribute names (OTEL standard)
GEN_AI_SYSTEM = "gen_ai.system"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_REQUEST_TEMPERATURE = "gen_ai.request.temperature"
GEN_AI_REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
GEN_AI_RESPONSE_FINISH_REASON = "gen_ai.response.finish_reasons"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_USAGE_TOTAL_TOKENS = "gen_ai.usage.total_tokens"
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"

# Phoenix-specific attribute names (for UI compatibility)
# Phoenix uses these flat names for its token count display
LLM_TOKEN_COUNT_PROMPT = "llm.token_count.prompt"
LLM_TOKEN_COUNT_COMPLETION = "llm.token_count.completion"
LLM_TOKEN_COUNT_TOTAL = "llm.token_count.total"
LLM_MODEL_NAME = "llm.model_name"
LLM_INVOCATION_PARAMETERS = "llm.invocation_parameters"

# OpenInference semantic conventions (used by Phoenix)
# See: https://github.com/Arize-ai/openinference
OPENINFERENCE_SPAN_KIND = "openinference.span.kind"

# Input/Output attributes - These show the actual prompts and responses in Phoenix UI
INPUT_VALUE = "input.value"
INPUT_MIME_TYPE = "input.mime_type"
OUTPUT_VALUE = "output.value"
OUTPUT_MIME_TYPE = "output.mime_type"

# Metadata attribute
METADATA = "metadata"

# Maximum length for input/output values to prevent huge traces
MAX_IO_VALUE_LENGTH = 10000

# Agent-specific attributes
AGENT_NAME = "agent.name"
AGENT_TASK_ID = "agent.task.id"
AGENT_STEP_INDEX = "agent.step.index"
AGENT_STEP_TYPE = "agent.step.type"

# Patterns to filter out noisy A2A SDK spans
NOISY_SPAN_PATTERNS = [
    "a2a.server.events.event_queue",
    "a2a.server.events.in_memory",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._validate",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._register",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._setup",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._send_push",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._cleanup",
    "a2a.server.request_handlers.default_request_handler.DefaultRequestHandler._track",
    "a2a.server.events.event_consumer",
    "a2a.utils.helpers",
]

_tracer: Optional[trace.Tracer] = None
_initialized = False


class FilteringSpanExporter(SpanExporter):
    """
    A span exporter wrapper that filters out noisy/low-value spans.
    
    This reduces trace clutter from A2A SDK auto-instrumentation while
    preserving meaningful Gen AI and agent workflow spans.
    """
    
    def __init__(self, wrapped_exporter: SpanExporter):
        self._wrapped = wrapped_exporter
    
    def export(self, spans):
        # Filter out noisy spans
        filtered_spans = []
        for span in spans:
            span_name = span.name
            # Keep spans that don't match noisy patterns
            is_noisy = any(pattern in span_name for pattern in NOISY_SPAN_PATTERNS)
            if not is_noisy:
                filtered_spans.append(span)
            else:
                logger.debug(f"Filtered out noisy span: {span_name}")
        
        if filtered_spans:
            return self._wrapped.export(filtered_spans)
        return SpanExportResult.SUCCESS
    
    def shutdown(self):
        return self._wrapped.shutdown()
    
    def force_flush(self, timeout_millis: int = 30000):
        return self._wrapped.force_flush(timeout_millis)


def init_telemetry(
    service_name: str = "k8s-debug-agent",
    service_version: str = "0.1.0",
) -> trace.Tracer:
    """
    Initialize OpenTelemetry with OTLP exporter and span filtering.
    
    Reads OTEL_EXPORTER_OTLP_ENDPOINT from environment for the collector endpoint.
    If not set, telemetry is disabled (no-op tracer).
    
    Filters out noisy A2A SDK auto-instrumentation spans to reduce clutter.
    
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
            insecure=True,  # For local/dev environments
        )
        # Wrap with filtering exporter to reduce noise
        filtering_exporter = FilteringSpanExporter(base_exporter)
        provider.add_span_processor(BatchSpanProcessor(filtering_exporter))
        logger.info(f"OTLP exporter configured for {otlp_endpoint} (with span filtering)")
    except Exception as e:
        logger.warning(f"Failed to configure OTLP exporter: {e}")
    
    # Set the global tracer provider BEFORE any A2A imports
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


@contextmanager
def trace_llm_call(
    operation: str,
    model: str,
    temperature: float = 0.0,
    system: str = "openai",
    agent_name: Optional[str] = None,
    max_tokens: Optional[int] = None,
):
    """
    Context manager for tracing LLM calls with Gen AI semantic conventions.
    
    Following: https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-events/
    Also sets Phoenix/OpenInference compatible attributes for UI display.
    
    Args:
        operation: The operation name (e.g., "chat", "completion")
        model: The model name/ID
        temperature: Model temperature setting
        system: The Gen AI system (default: "openai")
        agent_name: Name of the agent making the call
        max_tokens: Maximum tokens for the request
        
    Yields:
        The span for additional attribute setting
    """
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"gen_ai.{operation}",
        kind=trace.SpanKind.CLIENT,
    ) as span:
        # Set OpenInference span kind for Phoenix UI
        span.set_attribute(OPENINFERENCE_SPAN_KIND, "LLM")
        
        # Set Gen AI semantic convention attributes (OTEL standard)
        span.set_attribute(GEN_AI_SYSTEM, system)
        span.set_attribute(GEN_AI_REQUEST_MODEL, model)
        span.set_attribute(GEN_AI_REQUEST_TEMPERATURE, temperature)
        span.set_attribute(GEN_AI_OPERATION_NAME, operation)
        
        # Set Phoenix-compatible attributes for UI display
        span.set_attribute(LLM_MODEL_NAME, model)
        span.set_attribute(LLM_INVOCATION_PARAMETERS, f'{{"temperature": {temperature}, "model": "{model}"}}')
        
        if max_tokens:
            span.set_attribute(GEN_AI_REQUEST_MAX_TOKENS, max_tokens)
        
        if agent_name:
            span.set_attribute(AGENT_NAME, agent_name)
        
        yield span


def _truncate(value: str, max_length: int = MAX_IO_VALUE_LENGTH) -> str:
    """Truncate a string to max length, adding indicator if truncated."""
    if len(value) <= max_length:
        return value
    return value[:max_length] + "... [truncated]"


def record_input(
    span: trace.Span,
    value: str,
    mime_type: str = "text/plain",
):
    """
    Record input value on a span for Phoenix UI display.
    
    This shows the actual prompt/input in Phoenix's span details.
    
    Args:
        span: The span to record on
        value: The input value (will be truncated if too long)
        mime_type: MIME type of the input (default: text/plain)
    """
    truncated = _truncate(value)
    span.set_attribute(INPUT_VALUE, truncated)
    span.set_attribute(INPUT_MIME_TYPE, mime_type)


def record_output(
    span: trace.Span,
    value: str,
    mime_type: str = "text/plain",
):
    """
    Record output value on a span for Phoenix UI display.
    
    This shows the actual response/output in Phoenix's span details.
    
    Args:
        span: The span to record on
        value: The output value (will be truncated if too long)
        mime_type: MIME type of the output (default: text/plain)
    """
    truncated = _truncate(value)
    span.set_attribute(OUTPUT_VALUE, truncated)
    span.set_attribute(OUTPUT_MIME_TYPE, mime_type)


def record_metadata(
    span: trace.Span,
    metadata: dict,
):
    """
    Record arbitrary metadata on a span.
    
    Args:
        span: The span to record on
        metadata: Dictionary of metadata key-value pairs
    """
    import json
    span.set_attribute(METADATA, json.dumps(metadata))


def record_llm_response(
    span: trace.Span,
    response: Any,
    finish_reason: Optional[str] = None,
):
    """
    Record LLM response details on a span, extracting token usage from AutoGen.
    
    Sets both OTEL Gen AI semantic convention attributes AND Phoenix-compatible
    attributes for proper UI display in Phoenix.
    
    Args:
        span: The span to record metrics on
        response: The AutoGen ChatResult or similar response object
        finish_reason: Override finish reason (if known)
    """
    # Try to extract cost/usage from AutoGen response
    if response is not None:
        # AutoGen stores usage in the cost property
        cost = getattr(response, 'cost', None)
        if cost and isinstance(cost, dict):
            # AutoGen cost format: {'usage_including_cached_inference': {...}, 'usage_excluding_cached_inference': {...}}
            usage = cost.get('usage_including_cached_inference', {})
            
            # Sum up tokens across all models
            total_input = 0
            total_output = 0
            for model_usage in usage.values():
                if isinstance(model_usage, dict):
                    total_input += model_usage.get('prompt_tokens', 0)
                    total_output += model_usage.get('completion_tokens', 0)
            
            total_tokens = total_input + total_output
            
            if total_input > 0:
                # OTEL Gen AI semantic convention
                span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, total_input)
                # Phoenix-compatible attribute
                span.set_attribute(LLM_TOKEN_COUNT_PROMPT, total_input)
                
            if total_output > 0:
                # OTEL Gen AI semantic convention
                span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, total_output)
                # Phoenix-compatible attribute
                span.set_attribute(LLM_TOKEN_COUNT_COMPLETION, total_output)
                
            if total_tokens > 0:
                # OTEL Gen AI semantic convention
                span.set_attribute(GEN_AI_USAGE_TOTAL_TOKENS, total_tokens)
                # Phoenix-compatible attribute
                span.set_attribute(LLM_TOKEN_COUNT_TOTAL, total_tokens)
                
            logger.debug(f"Recorded token usage: input={total_input}, output={total_output}, total={total_tokens}")
        
        # Try to extract output message from chat history
        chat_history = getattr(response, 'chat_history', None)
        if chat_history and isinstance(chat_history, list) and len(chat_history) > 0:
            # Get the last assistant message as output
            for msg in reversed(chat_history):
                if isinstance(msg, dict) and msg.get('role') != 'user':
                    content = msg.get('content', '')
                    if content:
                        record_output(span, str(content))
                        break
    
    # Record finish reason
    if finish_reason:
        span.set_attribute(GEN_AI_RESPONSE_FINISH_REASON, [finish_reason])
    else:
        # Default to "stop" for successful completions
        span.set_attribute(GEN_AI_RESPONSE_FINISH_REASON, ["stop"])


@contextmanager
def trace_agent_step(
    step_type: str,
    step_index: int = 0,
    task_id: Optional[str] = None,
):
    """
    Context manager for tracing agent workflow steps.
    
    Args:
        step_type: Type of step (e.g., "planning", "execution", "evaluation")
        step_index: Index of the current step
        task_id: Optional task identifier
        
    Yields:
        The span for additional attribute setting
    """
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"agent.{step_type}",
        kind=trace.SpanKind.INTERNAL,
    ) as span:
        span.set_attribute(AGENT_STEP_TYPE, step_type)
        span.set_attribute(AGENT_STEP_INDEX, step_index)
        
        if task_id:
            span.set_attribute(AGENT_TASK_ID, task_id)
        
        yield span


def record_error(span: trace.Span, error: Exception):
    """Record an error on a span."""
    span.set_status(trace.Status(trace.StatusCode.ERROR, str(error)))
    span.record_exception(error)

