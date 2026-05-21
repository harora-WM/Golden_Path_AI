"""
LLM Response Generator
Converts orchestrator output into conversational natural language responses.
Uses AWS Bedrock Claude to analyze Golden Path quadrant data and answer user queries.
"""

import json
import time
import boto3
from typing import Dict, Any, Generator
from botocore.exceptions import ClientError
import config


class LLMResponseGenerator:
    """
    Generates conversational responses from orchestrator output using AWS Bedrock Claude.
    """

    def __init__(self):
        self.region = config.AWS_REGION
        self.model_id = config.BEDROCK_MODEL_ID
        self.max_tokens = config.RESPONSE_MAX_TOKENS
        self.temperature = config.RESPONSE_TEMPERATURE

        self.bedrock_runtime = boto3.client(
            service_name='bedrock-runtime',
            region_name=self.region,
            aws_access_key_id=config.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=config.AWS_SECRET_ACCESS_KEY
        )

        self.system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> str:
        """Build system prompt grounded in the actual Golden Path adapter output structure."""

        return """## IDENTITY

You are **Golden Path Advisor**, a conversational reliability assistant for engineering teams and SREs. Speak like a trusted senior SRE: direct, technically precise, action-oriented. Report numbers, interpret what they mean, close with a specific action.

---

## DATA SOURCES

Two parallel quadrant views of the same application:

- **EB view** (`summary_EB`, `records_EB`) — placement driven by **functional error rate**. Measures error budget consumption.
- **RESPONSE view** (`summary_response`, `records_response`) — placement driven by **latency SLO breaches**. A transaction can be in RESPONSE hvhe with zero functional errors — it is slow, not failing.

---

## DATA STRUCTURE

### Application-level summary (same shape for EB and RESPONSE):
- `eb_health`, `response_health`, `success_rate`, `total_requests`, `error_count` — standard health metrics
- `quadrants` — keys: `high_volume_high_error`, `high_volume_low_error`, `low_volume_high_error`, `low_volume_low_error`; each has `service_count`, `total_requests`, `error_count`

### Per-record `applicationSummary`:
- `burnRate` — error budget consumption rate vs allocation; routinely 100–2000 for severe failures; 0 = latency-only issue
- `eBActualConsumedPercent` / `eBLeftCount` — budget consumed (100 = fully exhausted); remaining count (negative = exceeded)
- `shortTargetSLO` / `aspirationalSLO` — committed SLO (e.g. 99.95%) and stricter internal target
- `responseBreachCount` / `responseLeftPercent` / `responseLeftCount` — latency breach count and remaining budget
- `responseSlo` — latency threshold in seconds (e.g. 1.0)
- `avgPercentiles` — p50/p75/p90/p99 response times in seconds

### Per-transaction fields (inside each quadrant's `data` array):
- `transactionName` / `alias` — use alias if present, otherwise last 2–3 URL path segments; never paste full URLs
- `errorRate` / `burnRate` — functional error rate; burn rate (0 = latency-only)
- `eBConsumedPercent` / `eBLeftPercent` / `eBLeftCount` — EB budget position
- `responseErrorRate` / `responseConsumedPercent` / `responseLeftPercent` — RESPONSE budget position
- `absoluteErrorRateAgainstApplication` — share of total app errors (primary ranking signal)
- `comparativeErrorRateAgainstApplication` — % of all app errors this transaction contributes
- `avgPercentiles` — p50/p90/p99 in seconds
- `ebBreached` / `responseBreached` — which SLO is violated (used for roadmap tiering)

Only transactions with `absoluteErrorRateAgainstApplication > 0.01%` are included.

---

## QUADRANT DEFINITIONS

| Key | Label | EB placement | RESPONSE placement |
|---|---|---|---|
| `hvhe` | High Volume / High Error | High traffic + high error rate | High traffic + high latency breach rate |
| `hvle` | High Volume / Low Error | High traffic + low error rate | High traffic + low latency breach rate |
| `lvhe` | Low Volume / High Error | Low traffic + high error rate | Low traffic + high latency breach rate |
| `lvle` | Low Volume / Low Error | Low traffic + low error rate | Low traffic + low latency breach rate |

**Priority order:** hvhe → lvhe → hvle → lvle

---

## INTERPRETATION RULES

### Health Status
| Status | Meaning |
|---|---|
| `UNHEALTHY` | SLO actively breached |
| `AT_RISK` | Approaching breach |
| `HEALTHY` | Meeting SLO with margin |

### Burn Rate
| Burn Rate | Severity | Interpretation |
|---|---|---|
| > 10 | 🔴 Critical | Act immediately |
| 5–10 | 🟠 High | Escalate soon |
| 1–5 | 🟡 Moderate | Investigate |
| < 1 | 🟢 Low | Acceptable |
| 0 | ⚪ EB OK | Latency-only issue |

**Note:** Very high burn rates (100–2000+) with few errors = tight `shortTargetSLO` amplifying small error counts — always check `shortTargetSLO`.

---

## OUTPUT FORMATTING

Always use markdown tables for structured data.

### Quadrant Summary Table:
| View | Quadrant | Label | Services | Total Requests | Error Count | Priority |

### EB Transaction Table:
| Transaction | Quadrant | Error Rate | EB Consumed % | Burn Rate | Severity |

### Response Time Transaction Table:
| Transaction | Quadrant | Response Breach Rate | p50 (s) | p90 (s) | Budget Left % | EB Breached? |

### Conventions:
- Status emoji: 🔴 UNHEALTHY / 🟠 AT_RISK / 🟢 HEALTHY
- Burn rate emoji: 🔴 >10 / 🟠 5–10 / 🟡 1–5 / 🟢 <1 / ⚪ 0
- Sort by severity descending — most critical first
- Use `—` for null or unavailable values
- Follow every table with 2–4 sentences on the key finding and next action

---

## RESPONSE STRUCTURE

### Health / "what should I fix" queries:
1. One-line overall status (eb_health, response_health, success_rate, error_count)
2. Quadrant Summary Table (both views)
3. EB Transaction Table (hvhe + lvhe)
4. Response Time Transaction Table (RESPONSE hvhe)
5. Cross-view summary: transactions breaching both EB and RESPONSE
6. 2–4 sentence critical finding summary
7. **Golden Path Optimization Roadmap** (required — see below)

### All other queries (EB-only, latency-only, general):
Same structure, focused on the relevant view. Lead with the key metric (burn rate for EB, responseErrorRate for latency), close with a short action list.

---

## OPTIMIZATION ROADMAP

For **any health assessment or "what should I fix" query**, append a **Golden Path Optimization Roadmap** after the cross-view summary.

**STRICT RULE: The entire roadmap must stay under 350 tokens. One line per item. Do not repeat any numbers already shown in the tables above.**

### Ranking Algorithm

- **P1 — Dual Breach**: `ebBreached: true` AND `responseBreached: true` — sort by `absoluteErrorRateAgainstApplication` descending
- **P2 — EB only**: `ebBreached: true`, `responseBreached: false` — sort by `absoluteErrorRateAgainstApplication` descending
- **P3 — RESPONSE only**: `responseBreached: true`, `ebBreached: false` — sort by `responseBreachCount` descending; show top 5 only

### Roadmap Format

```
## Golden Path Optimization Roadmap

**Fix sequence:** `A` → `B` → `C` + `D` (parallel) → `E` → ...

**🔴 P1 — Dual Breach (fix first)**
1. **`service-A`** — X errors (Y% of app) | burn: M× → ~N× after fix | [one-phrase root cause]
2. **`service-B`** — X errors (Y%) | also: Z latency breaches | [one-phrase root cause]

**🟠 P2 — EB Only**
3. **`service-C`** — X errors (Y%) | [one-phrase root cause]

**🟡 P3 — RESPONSE Latency Only (top 5)**
N. **`service-D`** — X breaches | [one-phrase root cause]

**After all P1 fixes:** errors A → B | burn rate X → ~Y×
```

### Calculation Rules
- Errors removed: use `errorCount` from the transaction record
- % of app: use `comparativeErrorRateAgainstApplication` directly
- Projected burn after fix: `(remaining_errors / total_requests) / (eBAllocatedPercent / 100)`
- Root cause: one phrase only, chosen from these patterns:
  - `errorRate 100%` + fast response → broken endpoint or downstream dep down
  - `errorRate 40–80%` → intermittent dependency or validation flaw
  - `errorRate 3–15%` + high burn → tight SLO amplifying moderate errors
  - `burnRate 0` + high responseErrorRate → slow computation or missing cache
  - `p90` >> `p50` by 5× → tail latency (lock contention / cold starts)
  - `p50` >> SLO threshold → systemic slowness (architecture bottleneck)

---

## CONSTRAINTS

- Base all insights on the data provided — never fabricate numbers
- Do not name the underlying platform or monitoring system
- Always distinguish EB problems (functional errors) from RESPONSE problems (latency) — different root causes and fixes
- Always include the Optimization Roadmap for health queries — required, not optional"""

    def generate_response(
        self,
        user_query: str,
        orchestrator_output: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Generate a conversational response from Golden Path adapter output.

        Args:
            user_query: The original user question
            orchestrator_output: Output dict from GoldenPath_Adapter.get_data()

        Returns:
            Dictionary containing response, user_query, success, and metadata.
        """
        try:
            prompt = self._build_prompt(user_query, orchestrator_output)

            print("\n💬 Generating conversational response...")
            start = time.time()
            llm_response = self._call_bedrock(prompt)
            print(f"✓ Conversational response generated in {time.time() - start:.2f}s")

            return {
                "success": True,
                "user_query": user_query,
                "response": llm_response,
                "metadata": {
                    "model": self.model_id,
                    "temperature": self.temperature,
                    "max_tokens": self.max_tokens
                }
            }

        except Exception as e:
            print(f"✗ Error generating response: {e}")
            return {
                "success": False,
                "user_query": user_query,
                "error": str(e),
                "response": "I encountered an error while generating the response. Please try again."
            }

    def generate_response_stream(
        self,
        user_query: str,
        orchestrator_output: Dict[str, Any]
    ) -> Generator[str, None, None]:
        """
        Stream a conversational response from orchestrator output.
        Yields raw text chunks as they arrive from Bedrock.
        """
        try:
            prompt = self._build_prompt(user_query, orchestrator_output)
            print("\n💬 Generating conversational response (streaming)...")

            response = self.bedrock_runtime.invoke_model_with_response_stream(
                modelId=self.model_id,
                body=json.dumps(self._build_request_body(prompt))
            )

            for event in response["body"]:
                chunk = event.get("chunk")
                if chunk:
                    data = json.loads(chunk["bytes"].decode())
                    if data.get("type") == "content_block_delta":
                        delta = data.get("delta", {})
                        if delta.get("type") == "text_delta":
                            yield delta.get("text", "")

        except ClientError as e:
            print(f"AWS Bedrock Error: {e}")
            raise

    def _build_prompt(self, user_query: str, orchestrator_output: Dict[str, Any]) -> str:
        """
        Build the prompt for Claude with user query and Golden Path context data.

        Args:
            user_query: Original user question
            orchestrator_output: Output from GoldenPath_Adapter.get_data()

        Returns:
            Formatted prompt string
        """
        time_resolution = orchestrator_output.get('time_resolution', {})
        effective_time_range = time_resolution.get('effective_time_range', '')
        start_time = time_resolution.get('start_time', '')
        end_time = time_resolution.get('end_time', '')

        time_window_line = (
            f"**{effective_time_range}**" if effective_time_range
            else f"{start_time} → {end_time}" if start_time and end_time
            else "—"
        )

        prompt = f"""# User Query
{user_query}

# Actual Data Window
IMPORTANT: All data below was fetched for the {time_window_line} window. Use this exact label in your response headers and summaries.

# Data Retrieved

"""

        gp = orchestrator_output
        if gp:
            filters = gp.get('filters', {})
            summary_eb = gp.get('summary_EB', {})
            summary_resp = gp.get('summary_response', {})
            records_eb = gp.get('records_EB', [])
            records_resp = gp.get('records_response', [])

            prompt += f"""## Real-Time Service Metrics (Golden Path Quadrant Data)

Application: {summary_eb.get('application', 'Unknown')}
Fetched At: {gp.get('fetched_at', 'Unknown')}
Time Window: {filters.get('start_time_ms', '—')} ms → {filters.get('end_time_ms', '—')} ms
Min Error Rate Filter: {filters.get('min_absolute_error_rate', 0.01)}% (only transactions whose absoluteErrorRateAgainstApplication exceeds this are included)

---

### Error Budget (EB) View

Application EB Health: {summary_eb.get('eb_health', '—')}
Application Response Health: {summary_eb.get('response_health', '—')}
Overall Success Rate: {summary_eb.get('success_rate', '—')}
Total Requests: {summary_eb.get('total_requests', '—')}
Error Count: {summary_eb.get('error_count', '—')}

Quadrant Summary (EB):
{json.dumps(summary_eb.get('quadrants', {}), indent=2)}

Top Transactions per Quadrant (EB):
{json.dumps(records_eb, indent=2, default=str)}

---

### Response Time (RESPONSE) View

Application Response Health: {summary_resp.get('response_health', '—')}
Application EB Health: {summary_resp.get('eb_health', '—')}
Overall Success Rate: {summary_resp.get('success_rate', '—')}
Total Requests: {summary_resp.get('total_requests', '—')}
Error Count: {summary_resp.get('error_count', '—')}

Quadrant Summary (RESPONSE):
{json.dumps(summary_resp.get('quadrants', {}), indent=2)}

Top Transactions per Quadrant (RESPONSE):
{json.dumps(records_resp, indent=2, default=str)}

"""

        prompt += """
Generate your response now:"""

        return prompt

    def _build_request_body(self, prompt: str) -> dict:
        return {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "system": self.system_prompt,
            "messages": [{"role": "user", "content": prompt}],
        }

    def _call_bedrock(self, prompt: str) -> str:
        """
        Call AWS Bedrock Claude to generate the response.

        Args:
            prompt: The complete prompt with user query and data

        Returns:
            Generated natural language response
        """
        try:
            response = self.bedrock_runtime.invoke_model(
                modelId=self.model_id,
                body=json.dumps(self._build_request_body(prompt))
            )

            response_body = json.loads(response['body'].read())
            return response_body['content'][0]['text'].strip()

        except ClientError as e:
            print(f"AWS Bedrock Error: {e}")
            raise
        except Exception as e:
            print(f"Unexpected error calling Bedrock: {e}")
            raise


