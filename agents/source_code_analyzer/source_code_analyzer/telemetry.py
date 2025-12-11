"""
OpenTelemetry instrumentation for the Source Code Analyzer Agent.

Follows the OpenTelemetry Semantic Conventions for Generative AI:
https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-events/

Also sets Phoenix/OpenInference compatible attributes for UI display.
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
LLM_TOKEN_COUNT_PROMPT = "llm.token_count.prompt"
LLM_TOKEN_COUNT_COMPLETION = "llm.token_count.completion"
LLM_TOKEN_COUNT_TOTAL = "llm.token_count.total"
LLM_MODEL_NAME = "llm.model_name"
LLM_INVOCATION_PARAMETERS = "llm.invocation_parameters"

# OpenInference semantic conventions (used by Phoenix)
OPENINFERENCE_SPAN_KIND = "openinference.span.kind"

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
    """A span exporter wrapper that filters out noisy/low-value spans."""
    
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
    service_name: str = "source-code-analyzer",
    service_version: str = "0.1.0",
) -> trace.Tracer:
    """Initialize OpenTelemetry with OTLP exporter and span filtering."""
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
    
    resource = Resource.create({
        ResourceAttributes.SERVICE_NAME: service_name,
        ResourceAttributes.SERVICE_VERSION: service_version,
        "deployment.environment": os.getenv("DEPLOYMENT_ENV", "development"),
    })
    
    provider = TracerProvider(resource=resource)
    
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
    """Context manager for tracing LLM calls with Gen AI semantic conventions."""
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"gen_ai.{operation}",
        kind=trace.SpanKind.CLIENT,
    ) as span:
        # Set OpenInference span kind for Phoenix UI
        span.set_attribute(OPENINFERENCE_SPAN_KIND, "LLM")
        
        # OTEL Gen AI semantic convention attributes
        span.set_attribute(GEN_AI_SYSTEM, system)
        span.set_attribute(GEN_AI_REQUEST_MODEL, model)
        span.set_attribute(GEN_AI_REQUEST_TEMPERATURE, temperature)
        span.set_attribute(GEN_AI_OPERATION_NAME, operation)
        
        # Phoenix-compatible attributes
        span.set_attribute(LLM_MODEL_NAME, model)
        span.set_attribute(LLM_INVOCATION_PARAMETERS, f'{{"temperature": {temperature}, "model": "{model}"}}')
        
        if max_tokens:
            span.set_attribute(GEN_AI_REQUEST_MAX_TOKENS, max_tokens)
        
        if agent_name:
            span.set_attribute(AGENT_NAME, agent_name)
        
        yield span


@contextmanager
def trace_agent_step(
    step_type: str,
    step_index: int = 0,
    task_id: Optional[str] = None,
):
    """Context manager for tracing agent workflow steps."""
    tracer = get_tracer()
    
    with tracer.start_as_current_span(
        f"agent.{step_type}",
        kind=trace.SpanKind.INTERNAL,
    ) as span:
        # Set OpenInference span kind for Phoenix UI
        span.set_attribute(OPENINFERENCE_SPAN_KIND, "AGENT")
        span.set_attribute(AGENT_STEP_TYPE, step_type)
        span.set_attribute(AGENT_STEP_INDEX, step_index)
        
        if task_id:
            span.set_attribute(AGENT_TASK_ID, task_id)
        
        yield span


def record_llm_response(
    span: trace.Span,
    response: Any,
    finish_reason: Optional[str] = None,
):
    """Record LLM response details on a span, extracting token usage."""
    if response is not None:
        cost = getattr(response, 'cost', None)
        if cost and isinstance(cost, dict):
            usage = cost.get('usage_including_cached_inference', {})
            
            total_input = 0
            total_output = 0
            for model_usage in usage.values():
                if isinstance(model_usage, dict):
                    total_input += model_usage.get('prompt_tokens', 0)
                    total_output += model_usage.get('completion_tokens', 0)
            
            total_tokens = total_input + total_output
            
            if total_input > 0:
                span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, total_input)
                span.set_attribute(LLM_TOKEN_COUNT_PROMPT, total_input)
                
            if total_output > 0:
                span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, total_output)
                span.set_attribute(LLM_TOKEN_COUNT_COMPLETION, total_output)
                
            if total_tokens > 0:
                span.set_attribute(GEN_AI_USAGE_TOTAL_TOKENS, total_tokens)
                span.set_attribute(LLM_TOKEN_COUNT_TOTAL, total_tokens)
    
    if finish_reason:
        span.set_attribute(GEN_AI_RESPONSE_FINISH_REASON, [finish_reason])
    else:
        span.set_attribute(GEN_AI_RESPONSE_FINISH_REASON, ["stop"])


def record_error(span: trace.Span, error: Exception):
    """Record an error on a span."""
    span.set_status(trace.Status(trace.StatusCode.ERROR, str(error)))
    span.record_exception(error)
