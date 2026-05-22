# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running

**Start the FastAPI server:**
```bash
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
# or equivalently:
python main.py
```

**Run the adapter standalone (writes `golden_path_output.json`):**
```bash
python GoldenPath_Adapter.py
```

**Test the timestamp resolver interactively:**
```bash
python timestamp.py "show errors in the last 15 minutes"
python timestamp.py  # runs built-in test suite
```

**Run the Streamlit UI** (requires FastAPI server running on port 8000):
```bash
streamlit run app.py
```

**Install dependencies:**
```bash
pip install -r requirements.txt
```

There is no automated test suite. Interactive CLI modes (`timestamp.py`, `GoldenPath_Adapter.py`) are the only test paths.

## Architecture

A FastAPI service that takes a natural language query, resolves timestamps, fetches Golden Path quadrant data, and returns a conversational LLM response.

**Files:**

| File | Purpose |
|---|---|
| `main.py` | FastAPI app + `GoldenPathOrchestrator` — coordinates the full pipeline |
| `GoldenPath_Adapter.py` | Fetches EB + RESPONSE quadrant data from the Watermelon API |
| `timestamp.py` | Resolves natural language time expressions to Unix ms timestamps |
| `llm_response_generator.py` | Builds prompts and calls AWS Bedrock Claude to generate responses |
| `app.py` | Streamlit chat UI — talks to `/query/gp/stream`, shows technical details panel |
| `config.py` | Loads all env vars from `.env` |
| `api_models.py` | Pydantic request/response models |

**Pipeline per request:**

```
POST /query/gp or /query/gp/stream
  │
  ├── 1. TimestampResolver.resolve_time_range(query)
  │       - Deterministic regex → LLM fallback → 2-hour hard fallback
  │       - Priority: query time expression → API-provided start/end → 2-hour fallback
  │       - Enforces minimum 2-hour window
  │
  ├── 2. GoldenPath_Adapter.get_data(application_id, project_id, start_time, end_time)
  │       - Keycloak password-grant → Bearer token
  │       - Hits EB + RESPONSE quadrant endpoints
  │       - Filters transactions with absoluteErrorRateAgainstApplication ≤ 1%
  │       - Returns summary_EB, records_EB, summary_response, records_response
  │
  └── 3. LLMResponseGenerator
          - Builds prompt with Golden Path data + time window
          - Calls AWS Bedrock Claude (claude-sonnet-4-6)
          - /query/gp        → blocking, returns full response
          - /query/gp/stream → SSE: metadata → token chunks → done
```

**Quadrant keys:** `hvhe` (high-volume/high-error), `hvle`, `lvhe`, `lvle` — priority order for diagnosis is hvhe → lvhe → hvle → lvle.

**`application_id` and `project_id`** always come from the API request body — never from config defaults.

**`GoldenPathOrchestrator`** is a singleton initialized at FastAPI startup via lifespan. If initialization fails (e.g., missing env vars), `_orchestrator` is set to `None` and all query endpoints return 503.

## API

```
GET  /                  health check
POST /query/gp          blocking response
POST /query/gp/stream   streaming SSE response
```

**Request body** (`QueryRequest`):
```json
{
  "query": "what is the health of my application?",
  "application_id": 2327006,
  "project_id": 2329158,
  "start_time": 1777919400000,
  "end_time": 1779301800000,
  "timezone": "America/New_York"
}
```
`start_time` / `end_time` are optional — only used when the query contains no time expression. `timezone` is optional (defaults to `"UTC"`) — IANA timezone name used to interpret wall-clock expressions in the query.

## Prompt engineering

All prompt logic lives in `llm_response_generator.py`:

- **System prompt** — `LLMResponseGenerator._build_system_prompt()` contains the full persona, data structure definitions, quadrant interpretation rules, output format (markdown tables), burn-rate severity thresholds, and the Optimization Roadmap generation algorithm including its ranking rules and token budget (≤350 tokens).
- **User prompt** — `_build_prompt()` serializes the adapter output (both EB and RESPONSE summaries + full raw records) into a structured text block. The complete `records_EB` / `records_response` lists (after error-rate filtering) are JSON-dumped into the prompt — the LLM receives full per-transaction detail.
- **`_build_request_body()`** is factored out separately so the same body format is used by both blocking (`invoke_model`) and streaming (`invoke_model_with_response_stream`) paths.

**Bedrock invocation:**
- Blocking: `bedrock_runtime.invoke_model()` → reads `response['body']` as bytes
- Streaming: `bedrock_runtime.invoke_model_with_response_stream()` → iterates `content_block_delta` / `text_delta` events
- Request body format: `anthropic_version: "bedrock-2023-05-31"` with `system` + `messages` (Messages API)

## Timestamp resolution

`timestamp.py` makes its own separate Bedrock call for time parsing (distinct from the main response generation call). The LLM fallback in `_parse_with_llm()` uses `temperature: 0.0` and `max_tokens: 128` — it extracts `{"start_time": ..., "end_time": ...}` or `{"ambiguous": true}` and returns `None` on ambiguity, which triggers the 2-hour hard fallback.

`resolve_time_range(query, timezone_str="UTC")` accepts an IANA timezone name. All wall-clock expressions ("yesterday", "this morning", "between 3pm and 5pm") are interpreted in that zone; returned timestamps are always UTC milliseconds. The return dict includes `index` (`"HOURLY"` for ≤3 days, `"DAILY"` for >3 days) and `index_reason`. The `timezone_str` flows from `QueryRequest.timezone` → both route handlers → `process_query` / `process_query_stream` → `_prepare_context` → `_resolve_timestamps` → `resolve_time_range()`.

## Adapter behavior

**Partial success:** `get_data()` returns `None` only if both EB and RESPONSE fetches fail. If one succeeds, the combined envelope is returned with the failed view as an empty list — the LLM receives whatever data is available.

**Data shaping:** `_build_summary()` uses only `records[0]` from each endpoint (top-5 API returns one summary record). The full record list is passed to the LLM prompt regardless.

**Filter threshold:** `MIN_ABS_ERROR_RATE = 0.01` (%) is applied per-transaction inside each quadrant's `data` array. It is a module-level constant in `GoldenPath_Adapter.py`.

## Streamlit UI

- Backend URL defaults to `http://localhost:8000`; overridable per-session in the sidebar.
- Sidebar has a **Timezone (IANA)** input (defaults to `"UTC"`) that is sent as `timezone` in every request payload.
- Chat history lives in `st.session_state.messages` — persists across Analyze clicks but lost on page refresh.
- SSE request timeout: 180 s (`requests.post(..., timeout=180)`).
- Watermelon API request timeout: 30 s (both EB and RESPONSE fetches).

## Configuration

All values loaded from `.env` via `config.py`. The app will crash on startup if any variable is missing — `config.py` casts `RESPONSE_MAX_TOKENS` and `RESPONSE_TEMPERATURE` directly without defaults.

Required `.env` variables:

```
# Keycloak auth
KEYCLOAK_URL=https://...
KEYCLOAK_CLIENT_ID=...

# Watermelon API
ADDRESS_GATEWAY_URL=https://...
GOLDEN_PATH_EB_API_URL=${ADDRESS_GATEWAY_URL}/api/transactions/top-5/quadrant/EB
GOLDEN_PATH_RESPONSE_API_URL=${ADDRESS_GATEWAY_URL}/api/transactions/top-5/quadrant/RESPONSE
WM_USERNAME=...
WM_PASSWORD=...

# AWS Bedrock
AWS_REGION=...
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
BEDROCK_MODEL_ID=...

# LLM generation
RESPONSE_MAX_TOKENS=4096
RESPONSE_TEMPERATURE=0.1
```

`GOLDEN_PATH_EB_API_URL` and `GOLDEN_PATH_RESPONSE_API_URL` use `${ADDRESS_GATEWAY_URL}` interpolation expanded by python-dotenv. SSL verification is disabled (`verify=False`) on all Watermelon API calls — expected for the sandbox environment.
