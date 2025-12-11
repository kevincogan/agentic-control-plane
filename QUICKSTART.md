# A2A Kubernetes Control Plane - Quickstart

Get the demo running in 5 minutes.

## Prerequisites

- Kubernetes cluster (kind, minikube, or real cluster)
- `kubectl` configured with cluster access
- [Kagenti operator](https://github.com/kagenti/kagenti-operator) installed
- OpenAI API key
- Python 3.12+ with `uv` installed

## 1. Deploy Components

```bash
# Deploy the k8s-readonly MCP server
kubectl apply -f deploy/k8s-readonly-server/

# Deploy the A2A bridge
kubectl apply -f deploy/a2a-bridge/

# Deploy the k8s-debug-agent
kubectl apply -f deploy/k8s-debug-agent/
```

## 2. Configure OpenAI API Key

```bash
kubectl create secret generic openai-secret \
  --namespace kagenti-agents \
  --from-literal=apikey='YOUR_OPENAI_API_KEY' \
  --dry-run=client -o yaml | kubectl apply -f -

# Restart the agent to pick up the new key
kubectl rollout restart deployment/k8s-debug-agent -n kagenti-agents
```

## 3. Add Test Namespace Access

The k8s-readonly-server restricts namespace access. Add any namespaces you want to debug:

```bash
kubectl set env deployment/k8s-readonly-server -n kagenti-agents \
  ALLOWED_NAMESPACES="default,kagenti-agents,kagenti-system,kube-system,test-app"
```

## 4. Verify Deployment

```bash
# Check all pods are running
kubectl get pods -n kagenti-agents

# Expected output:
# NAME                                   READY   STATUS    RESTARTS   AGE
# a2a-bridge-xxxxx                       1/1     Running   0          1m
# k8s-debug-agent-xxxxx                  1/1     Running   0          1m
# k8s-readonly-server-xxxxx              1/1     Running   0          1m

# Check the Agent CR is registered
kubectl get agents -n kagenti-agents

# Optional: check AgentCard(s) if your Kagenti operator is creating them
kubectl get agentcards -A | grep -i k8s-debug-agent || true
```

## 5. Connect the A2A Bridge

Port-forward the in-cluster A2A bridge to your local machine:

```bash
kubectl port-forward -n kagenti-agents svc/a2a-bridge 8000:8000
```

## 6. Add to Claude/MCP Client

```bash
# For Claude Code CLI
claude mcp add a2a-mcp -t http http://localhost:8000/mcp

# Verify connection
claude mcp list
```

## 7. Run the Demo

You can now ask Claude questions like:

> "What agents are available in my cluster?"

> "Why is the crashy-app pod in the test-app namespace crashing?"

Claude will:
1. Discover agents via the A2A bridge
2. Delegate to the k8s-debug-agent
3. The agent fetches logs, events, and pod status
4. Returns a diagnosis with remediation steps

## Quick Test (Without Claude)

Test the flow programmatically:

```bash
cd tools/a2a_bridge_server
uv sync

uv run python -c "
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with streamablehttp_client(url='http://localhost:8000/mcp') as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            
            # Discover agents
            result = await session.call_tool('list_agents', {'all_namespaces': True})
            print(result.content[0].text)

asyncio.run(main())
"
```

## Architecture Overview

```mermaid
flowchart LR
  subgraph Local["Your machine"]
    C["Claude / MCP client"]
    PF["kubectl port-forward<br/>svc/a2a-bridge 8000:8000"]
    C -->|"MCP over HTTP<br/>http://localhost:8000/mcp"| PF
  end

  subgraph Cluster["Kubernetes cluster"]
    subgraph NS["kagenti-agents namespace"]
      B["A2A bridge<br/>(MCP server)"]
      A["k8s-debug-agent<br/>(A2A agent)"]
      M["k8s-readonly-server<br/>(MCP server/tools)"]
    end
    K["Kubernetes API"]
  end

  PF -->|"to ClusterIP service"| B
  B -->|"A2A protocol"| A
  A -->|"MCP (in-cluster)"| M
  M -->|"K8s API requests"| K
  B -.->|"Discovery (list/watch Agent/AgentCard CRDs)"| K
```

## Troubleshooting

### Agent returns "no logs provided"
The k8s-readonly-server may not have access to the namespace. Update `ALLOWED_NAMESPACES`:
```bash
kubectl set env deployment/k8s-readonly-server -n kagenti-agents \
  ALLOWED_NAMESPACES="default,kagenti-agents,kagenti-system,kube-system,YOUR_NAMESPACE"
```

### Agent returns API key error
Update the OpenAI secret and restart:
```bash
kubectl create secret generic openai-secret \
  --namespace kagenti-agents \
  --from-literal=apikey='YOUR_KEY' \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl rollout restart deployment/k8s-debug-agent -n kagenti-agents
```

### AgentCard not showing up
Check that the kagenti operator is running:
```bash
kubectl get pods -n kagenti-system
kubectl logs -n kagenti-system deployment/kagenti-controller-manager --tail=20
```

### MCP connection fails
Ensure port-forward is running:
```bash
kubectl port-forward -n kagenti-agents svc/a2a-bridge 8000:8000
```

## Observability with Phoenix

All agents and MCP servers publish OpenTelemetry telemetry following the [Gen AI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-events/).

This satisfies [GitHub Issue #9](https://github.com/kagenti/agentic-control-plane/issues/9): *"Agents and MCP Servers publish telemetry that may be visualized via the Kagenti Phoenix integration."*

### Deploy Phoenix (optional)

```bash
# Create observability namespace
kubectl create namespace observability

# Deploy Phoenix for trace visualization
kubectl apply -f https://raw.githubusercontent.com/Arize-ai/phoenix/main/k8s/phoenix.yaml -n observability

# Port-forward Phoenix UI
kubectl port-forward -n observability svc/phoenix 6006:6006
```

Access Phoenix at: `http://localhost:6006`

### Span Filtering

The telemetry implementation includes automatic filtering of noisy low-level spans from the A2A SDK. This keeps traces clean and focused on meaningful operations:

- ✅ **Kept**: `gen_ai.chat`, `agent.workflow`, `agent.step_execution`, `k8s.*` spans
- ❌ **Filtered**: `a2a.server.events.event_queue.*`, internal handler spans

This significantly reduces trace clutter while preserving the important operations.

### Configure Telemetry Endpoint

The deployments are pre-configured to send traces to `http://phoenix.observability.svc.cluster.local:4317`. To change this:

```bash
# Update the OTEL endpoint for all agents
kubectl set env deployment/k8s-debug-agent -n kagenti-agents \
  OTEL_EXPORTER_OTLP_ENDPOINT="http://your-collector:4317"

kubectl set env deployment/a2a-bridge -n kagenti-agents \
  OTEL_EXPORTER_OTLP_ENDPOINT="http://your-collector:4317"

kubectl set env deployment/k8s-readonly-server -n kagenti-agents \
  OTEL_EXPORTER_OTLP_ENDPOINT="http://your-collector:4317"
```

### Verify Traces Are Working

Check that telemetry is initialized in agent logs:

```bash
kubectl logs -n kagenti-agents deployment/k8s-debug-agent | grep -i "telemetry\|otel"
# Expected: "Initializing OpenTelemetry with endpoint: ..."
# Expected: "Telemetry initialized"
```

Query Phoenix for trace count:

```bash
curl -s http://localhost:6006/graphql -H "Content-Type: application/json" \
  -d '{"query": "{ projects { edges { node { name traceCount } } } }"}' | python3 -m json.tool
```

### Telemetry Attributes

The following [Gen AI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-events/) are implemented:

**LLM/Gen AI Attributes (OTEL Standard):**

| Attribute | Description |
|-----------|-------------|
| `gen_ai.system` | The LLM provider (e.g., "openai") |
| `gen_ai.request.model` | Model name being used |
| `gen_ai.request.temperature` | Temperature setting |
| `gen_ai.request.max_tokens` | Max tokens setting |
| `gen_ai.operation.name` | Operation type (e.g., "chat") |
| `gen_ai.usage.input_tokens` | Prompt tokens used |
| `gen_ai.usage.output_tokens` | Completion tokens generated |
| `gen_ai.usage.total_tokens` | Total tokens (input + output) |
| `gen_ai.response.finish_reasons` | Reason generation finished |

**Phoenix UI Attributes (for visualization):**

| Attribute | Description |
|-----------|-------------|
| `llm.token_count.prompt` | Prompt tokens (Phoenix UI display) |
| `llm.token_count.completion` | Completion tokens (Phoenix UI display) |
| `llm.token_count.total` | Total tokens (Phoenix UI display) |
| `llm.model_name` | Model name for Phoenix |
| `input.value` | The actual prompt/input text |
| `output.value` | The actual LLM response text |
| `metadata` | JSON with operation details (agent, task_id, step_index) |
| `openinference.span.kind` | Span type for Phoenix (LLM, AGENT) |

**Agent Workflow Attributes:**

| Attribute | Description |
|-----------|-------------|
| `agent.name` | Name of the agent |
| `agent.task.id` | Task identifier |
| `agent.step.index` | Current step number |
| `agent.step.type` | Type of step (planning, execution, evaluation) |
| `agent.goal` | The user's original query |
| `agent.operation` | Current operation description |

**A2A Protocol Attributes:**

| Attribute | Description |
|-----------|-------------|
| `a2a.operation` | A2A operation type (send_message, discover) |
| `a2a.agent.name` | Target agent name |
| `a2a.agent.url` | Target agent URL |

**MCP/Kubernetes Attributes:**

| Attribute | Description |
|-----------|-------------|
| `mcp.tool.name` | MCP tool being invoked |
| `mcp.tool.namespace` | Kubernetes namespace context |
| `k8s.operation` | Kubernetes API operation |

### What You'll See in Phoenix

When viewing traces in Phoenix, each LLM span shows:

- **Input tab**: The actual prompt sent to the LLM
- **Output tab**: The response received from the LLM
- **Token counts**: Prompt, completion, and total tokens
- **Latency**: Time taken for each operation
- **Metadata**: Operation name, agent name, task ID, step index

Example span data:
```
Span: gen_ai.chat
  Latency: 2.3s
  Tokens: prompt=1,200, completion=150, total=1,350
  Input: "User's query: Why is crashy-app crashing?..."
  Output: "The pod is failing due to database connection..."
  Metadata: {"operation": "Report generation", "agent": "Report_Generator", "task_id": "..."}
```

