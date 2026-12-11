# AI Portfolio Assistant

## Current production status

On 2026-12-10, the deployed assistant returned a real portfolio answer through
the production website. The operator also verified persistent usage accounting
and both SQLite emergency controls. The verified backend source is commit
`0fafcd782d6dc6d1c1b78018e488f3ee34ff9833`; its immutable image is
`ghcr.io/timoajayi/ai-portfolio-assistant@sha256:0b3836412c6e9817a53488bd8e2f7661049d817c1bbe2960dd2bec3cabc4dff3`.
This records a successful production request, not a guarantee of future provider
availability or a statement about every current Vercel access-gate setting.

See [Vercel / Render production integration](docs/production-integration.md).
Phase-specific sections below record implementation history; statements about
features being absent or production still pending describe those earlier phases,
not the current deployed baseline.

A retrieval-augmented AI assistant that answers questions about my projects, technical skills, engineering experience, and current work using information grounded in my portfolio knowledge base.

The project combines **hybrid retrieval, query routing, Google Gemini, and FastAPI** to provide concise, portfolio-specific answers while reducing unsupported responses.

It is designed to power the conversational AI experience integrated into my AI Engineer portfolio website.

---

## Overview

A traditional portfolio requires visitors to manually browse project pages, skills, and experience sections.

The AI Portfolio Assistant provides a conversational interface instead. A recruiter, hiring manager, or technical visitor can ask questions such as:

- What AI projects has Timothy built?
- Has Timothy worked with RAG?
- What experience does Timothy have with Docker?
- What did Timothy contribute to the BundesHost project?
- What is Timothy currently working on?

Rather than relying only on the language model's general knowledge, the assistant retrieves relevant information from a dedicated portfolio knowledge base and uses that context to generate the response.

---

## Key Features

- Portfolio-specific Retrieval-Augmented Generation (RAG)
- Google Gemini embeddings and response generation
- Hybrid semantic and BM25 lexical retrieval
- Deterministic query expansion
- Intent-aware routing for broad project queries
- Structured portfolio knowledge base
- Grounded response generation
- FastAPI REST API
- Input validation and CORS configuration
- Retrieval and query-routing evaluation suites
- Integration with a Next.js portfolio frontend

---

## Architecture

```text
Browser
  | same-origin session request + Turnstile proof
  v
Next.js /api/chat/session -- server-side Siteverify --> FastAPI session issuer
  | secure HttpOnly session cookie
  | same-origin /api/chat request
  v
Next.js authenticated gateway
  | scoped bearer + signed, body/session-bound assertion
  v
FastAPI ASGI adapter: POST /internal/session-chat
  | scoped authentication -> assertion verification -> durable replay claim
  | trusted identity -> verified session/IP/global admission
  v
Query Router
       |
       +-------------------------------+
       |                               |
       | Focused Question              | Project Collection Question
       v                               v
Hybrid Retrieval                Project Overview Retrieval
       |                               |
       | Semantic Search               | One overview per project
       | + BM25                        |
       | + Query Expansion             |
       +---------------+---------------+
                       |
                       v
               Retrieved Context
                       |
                       v
                 Google Gemini
                       |
                       v
                Grounded Response
                       |
                       v
                Browser
```

Production chat uses the authenticated internal session-chat adapter, not the
legacy `POST /chat` handler. The legacy route is denied by the production
deployment policy.

The system uses two retrieval paths.

For focused questions, such as:

> Has Timothy used Docker?

the assistant performs hybrid semantic and lexical retrieval to identify the most relevant portfolio chunks.

For collection-style questions, such as:

> What AI projects has Timothy worked on?

the query router switches to project-overview retrieval so that the response receives coverage across the complete project portfolio rather than only the most semantically similar chunks.

---

## Retrieval Pipeline

### 1. Knowledge Base

Portfolio information is stored in:

```text
data/portfolio.md
```

The knowledge base contains structured information about:

- professional profile
- technical skills
- AI and machine-learning projects
- project contributions
- professional background
- current technical focus
- languages

#### Knowledge-base privacy boundary

The RAG source and its derived index contain professional portfolio information
used to answer questions about experience, education, skills, qualifications,
and projects. They exclude private CV documents, residential addresses, personal
telephone numbers, dates of birth, and private reference contact details. The
generated index stores the approved source text alongside vectors; its source
digest and chunk validation keep it aligned with `data/portfolio.md`. Private CV
documents are not backend knowledge sources.

### 2. Chunking

`src/chunking.py` converts the portfolio knowledge base into retrieval chunks.

Larger projects are separated into focused sections such as overview, contributions, infrastructure, and application details.

The current knowledge base produces **18 retrieval chunks**.

### 3. Semantic Retrieval

`src/embeddings.py` uses Google's embedding model to create vector representations of portfolio chunks and visitor questions.

The current embedding model is:

```text
gemini-embedding-001
```

Document chunks and user queries use their corresponding retrieval task types.

Document vectors are generated by explicit ingestion and persisted as a JSON
artifact. Importing retrieval or the API and starting the server never generate
document embeddings. Only actual focused queries request a query embedding.
SDK clients are constructed lazily on first use, so imports and successful
index-loading startup construct no provider clients. Application shutdown closes
clients that were used; explicit ingestion closes its embedding client too.

### Persistent index and ingestion

Generate the index explicitly in an authorized build/development environment:

```sh
.venv/bin/python -B -m src.ingest
```

**This command calls Gemini's embedding API and may incur charges.** It is
separate from the network-free runtime index loader and offline unit tests.
It is never run automatically on startup. Set `GOOGLE_API_KEY` and the existing
timeout settings first. No generation model requests are made during ingestion.

`RAG_INDEX_PATH` defaults to `data/index/portfolio.json`. Relative values resolve
from this repository's root, independent of the current working directory;
absolute paths can refer to a mounted artifact. Empty values are rejected.

The strict version-1 JSON format contains:

```text
schema_version: 1
embedding_model: gemini-embedding-001
embedding_dimensions: 3072
source_sha256: SHA-256 of the exact portfolio.md bytes
chunking_version: 1
chunks: [{id, heading, text, embedding}, ...]
```

Chunk IDs are SHA-256 hashes of the chunking-version prefix and complete chunk
text. Unchanged chunks have stable IDs. Document and query embeddings explicitly
request the same 3072 dimensions from the existing embedding model.

Ingestion captures the knowledge file once, applies the existing section and
project chunking rules, and generates document embeddings. It validates the
entire artifact before writing a temporary file in the target directory, flushes
and fsyncs that file, then atomically replaces the destination. Generation,
validation, write, or replacement failures leave the previous destination
intact; temporary files are cleaned up. The source is checked again before
publication to reject changes made while embeddings were generated. Atomic
replacement prevents partial JSON visibility; it is not a directory-fsync
guarantee against every power-loss scenario. Avoid concurrent ingestion jobs.

Startup validates exact top-level/chunk fields, schema/chunking versions, model,
dimensions, source hash, chunk count/order/IDs, headings and text, duplicate IDs,
nonempty chunk bodies, and finite numeric nonzero vectors. Booleans and numeric
strings are not vector numbers. Duplicate JSON keys, NaN/Infinity, and files
larger than 16 MiB are rejected. JSON is data only: no pickle or executable
deserialization is used. Hashes establish freshness and content consistency;
they do not authenticate the producer or prove embedding quality.

The FastAPI lifespan loads and validates the artifact once, builds the BM25
index locally, and stores a retrieval snapshot on the app. Both focused and
collection answers use that snapshot. Changing knowledge or replacing the
artifact does not hot-reload a running worker. After editing knowledge, regenerate
the index and restart/deploy the matching pair. Any source byte change, including
whitespace, invalidates an old artifact at the next startup. Bump
`CHUNKING_VERSION` when chunking/ID semantics change and `SCHEMA_VERSION` when
the serialized format changes, then regenerate.

Deploy the reviewed `data/portfolio.md` and its generated artifact together in
the image/release, or mount the artifact at `RAG_INDEX_PATH`. The runtime only
needs read access to the index; temporary-file permissions default to owner
read/write, so grant the runtime service user read access during packaging.
Generate in a controlled build job, transfer the complete artifact securely, and
start the server only after both files are present. Every worker loads the same
artifact without embedding charges. Runtime credentials are still needed for
query embeddings and generation. Do not generate in every replica's startup.

The default `data/index/` directory is **Git-ignored**. This keeps generated
vectors and copied portfolio text out of source history and avoids committing
unreviewed knowledge. The tradeoff is that cloning the repository does not
provide a runnable retrieval artifact: it must be generated or supplied by the
deployment process. Custom paths outside `data/index/` need their own ignore
rule or must remain outside the repository. Do not force-add generated artifacts
without an explicit content review and approval.

Missing, corrupt, incompatible, or stale artifacts fail startup with a generic
message; the server never silently regenerates them. Operator logs include a
safe diagnostic code such as `missing_index`, `stale_source`, `embedding_model`,
`embedding_dimensions`, `vector_dimensions`, `chunk_mismatch`, or
`invalid_json_or_unreadable_index`. For missing indexes, verify the configured
path and artifact packaging/read permissions. For stale/chunk-mismatch errors,
verify that the source, chunking code, and artifact belong to the same release;
regenerate in the authorized ingestion environment. For malformed/model/dimension
errors, replace the artifact with a validated one instead of editing vectors by
hand. Ingestion failures print no provider exception text or secrets.

### 4. BM25 Lexical Retrieval

Semantic similarity is combined with BM25 lexical retrieval.

This helps the system retrieve information containing important technical terms such as:

- MLflow
- Docker
- RAG
- FastAPI
- project names

The hybrid retrieval score currently combines:

```text
85% semantic similarity
15% normalized lexical relevance
```

### 5. Query Expansion

`src/query_expansion.py` provides deterministic expansion for selected technical terms and phrases.

Examples include mappings between:

```text
RAG -> retrieval-augmented generation
experiment tracking -> MLflow / model tracking
independently -> solo project / individual project
```

This improves retrieval without requiring an additional language-model request.

### 6. Query Routing

Not every question should use the same retrieval strategy.

`src/query_router.py` identifies broad questions asking about the project portfolio as a collection.

Focused questions use:

```text
Hybrid semantic + BM25 retrieval
        |
        v
Top 3 relevant chunks
```

Broad project questions use:

```text
Project collection route
        |
        v
One representative overview per project
```

This prevents broad questions from returning only the projects that happen to have the highest semantic similarity.

---

## Grounded Generation

After retrieval, the selected portfolio context is provided to Google Gemini.

The generation prompt instructs the model to:

- answer using only retrieved portfolio information
- avoid inventing projects, skills, employers, qualifications, or results
- distinguish completed projects from projects still in development
- state when requested information is unavailable
- keep answers concise and useful for recruiters and technical visitors

This makes retrieval the source of portfolio facts while the language model handles natural-language response generation.

---

## API

The assistant is exposed through a FastAPI backend.

### Health Check

```http
GET /health
```

Example response:

```json
{
  "status": "ok",
  "service": "AI Portfolio Assistant"
}
```

### Chat

```http
POST /chat
```

Example request:

```json
{
  "message": "Has Timothy used Docker?"
}
```

Example response structure:

```json
{
  "answer": "..."
}
```

Messages are validated before processing and are limited to 1,000 characters.
The only accepted JSON field is `message`. Successful responses remain
`{"answer": "..."}`.

### Readiness

`GET /ready` returns HTTP 200 with `{"status":"ready"}` only while a validated
index is loaded. Before lifespan startup or after shutdown, it returns 503 with
`{"status":"not_ready"}` if the app is served without a completed lifespan.
`GET /health` retains its original response. Neither endpoint contacts Gemini
or reveals paths, credentials, or configuration details. Readiness does not
check live provider availability or quota. A normal server with a missing or
invalid artifact fails startup altogether, so it will not serve either endpoint;
deployment readiness probes must also treat an unreachable server as unready.

### Reliability and cost controls

Settings are read at startup. `GEMINI_NETWORK_POLICY` accepts `auto` or `ipv4`.
`CHAT_DEADLINE_SECONDS` accepts finite numeric
seconds between 0.01 and 120 inclusive; its default is 40. Fractional values
support short offline tests. Other numeric settings below are positive integers.
Invalid values fail startup without echoing the supplied value. Restart after changing settings.
The generation and embedding models and hybrid retrieval ranking are unchanged.

| Environment variable | Default | Meaning |
| --- | ---: | --- |
| `GEMINI_NETWORK_POLICY` | auto | SDK networking, or opt-in IPv4 source binding for synchronous Gemini requests |
| `CHAT_DEADLINE_SECONDS` | 40 | Overall chat-processing deadline in seconds, monotonic |
| `GEMINI_EMBEDDING_TIMEOUT_MS` | 10000 | Embedding HTTP request timeout in milliseconds |
| `GEMINI_GENERATION_TIMEOUT_MS` | 20000 | Generation HTTP request timeout in milliseconds |
| `GEMINI_MAX_OUTPUT_TOKENS` | 1024 | Combined thinking and visible output ceiling; integer from 1 to 65536 |
| `GEMINI_THINKING_LEVEL` | LOW | Thinking level for `gemini-3.8-flash`: LOW, MEDIUM, or HIGH |
| `CHAT_MAX_BODY_BYTES` | 8192 | Maximum chat request body, measured in bytes |
| `CHAT_MAX_CONCURRENT` | 4 | Admitted chat requests per worker process |
| `CHAT_RATE_LIMIT_REQUESTS` | 20 | Requests per peer address per fixed window |
| `CHAT_RATE_LIMIT_WINDOW_SECONDS` | 60 | Fixed-window duration in seconds |
| `CHAT_RATE_LIMIT_MAX_CLIENTS` | 1024 | Maximum live rate-limit entries per process |

Both Gemini clients explicitly use one total attempt (zero automatic retries).
This was checked against the installed `google-genai` 2.30.1 SDK: `HttpOptions`
uses milliseconds, and `HttpRetryOptions.attempts` includes the initial request.
Embedding timeouts cover explicit ingestion as well as question embeddings.

### Generation completion and token budgets

The initial evaluation settings are `GEMINI_MAX_OUTPUT_TOKENS=1024` and
`GEMINI_THINKING_LEVEL=LOW`; these are starting points, not measured optimal
values. The token ceiling includes thinking as well as visible answer tokens,
so even a concise answer can be truncated when the combined ceiling is too low.
The existing concise, portfolio-grounded answer instructions remain in place.
An existing `.env` or process environment overrides these defaults; review any
older `GEMINI_MAX_OUTPUT_TOKENS=512` setting before a controlled live test.

The installed `google-genai` 2.30.1 supports
`GenerateContentConfig.thinking_config.thinking_level`. The unchanged
`gemini-3.8-flash` model supports LOW, MEDIUM, and HIGH. MINIMAL and disabling
thinking are not offered by this application; incompatible or invalid settings
fail configuration validation instead of silently falling back. See the
[model guide](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/guides/gemini-3-8-flash)
and [thinking token limits](https://aistudio.google.com/docs/thinking#token-limits).

Only nonempty visible text with explicit `STOP` completion is returned as
`{"answer": "..."}`. `MAX_TOKENS` and `CONTINUATION` are incomplete responses;
safety blocks, missing candidates/reasons, malformed reasons, and all other
finish reasons are also rejected with the existing sanitized HTTP 502 body.
The application does not retry generation or request continuation. The
generation config explicitly sets the SDK's public
`automatic_continuation=False` option: a provider `CONTINUATION` response with
a continuation token is returned to application validation and rejected, rather
than followed by another generation HTTP request. This is independent of
`HttpRetryOptions(attempts=1)`, which separately disables HTTP retries. Offline
tests exercise both policies using the actual SDK with an in-memory transport.
The 20-second generation transport timeout, 40-second overall deadline, one SDK
attempt, and concurrency lifecycle are unchanged.

When a response is available before the deadline, the existing request log
includes a `generation` object with an allowlisted `finish_reason` category and
optional `prompt_token_count`, `candidates_token_count`, `thoughts_token_count`,
and `total_token_count`. Missing or malformed counts become null rather than
zero. Unknown reason strings become `UNKNOWN`; malformed and missing reasons
use fixed categories. No raw metadata, free-form finish messages, response or
thought text, prompts, context, or credentials are logged or exposed publicly.
Workers completing after a deadline cannot emit a later success log or add
generation metadata to that completed request.

`STOP` confirms provider completion, not factual correctness or grammatical
completeness. Grounding still depends on retrieved knowledge and the prompt.
These settings require controlled live evaluation; they cannot guarantee that
every answer fits the budget or arrives before the deadline.

### Gemini network policy

The default `GEMINI_NETWORK_POLICY=auto` leaves the SDK's transport selection,
IPv4/IPv6 behavior, environment/system proxy handling, and TLS configuration
unchanged. No startup connectivity probes or automatic family switching occur.

On a direct network where IPv6 is unusable but IPv4 works, explicitly select:

```env
GEMINI_NETWORK_POLICY=ipv4
```

Apply the setting to the affected deployment/process and restart it through
your normal deployment procedure. It is not automatically written to `.env`
or enabled on every environment. Changing the policy does not require ingestion
or a new persistent index. A temporary verification server can receive the
setting through its environment without changing or restarting another server.

All three paths use the same provider options factory: query embeddings,
explicit document ingestion, and answer generation. The IPv4 option uses the
SDK's public `types.HttpOptions(client_args={"transport": ...})` passthrough and
HTTPX's public `HTTPTransport(local_address="0.0.0.0", verify=True, retries=0)`.
The local wildcard is an IPv4 source bind, **not a Google destination IP**.
The OS rejects incompatible IPv6 source/destination combinations before their
connect attempts; IPv4 destinations are still obtained through normal DNS.
The official SDK hostname remains intact for HTTP routing, TLS hostname
verification, and SNI. Certificate validation stays enabled, with HTTPX's normal
CA configuration including `SSL_CERT_FILE`/`SSL_CERT_DIR`. There is no global
socket patch, DNS change, provider IP list, or effect on unrelated HTTP clients.

The existing embedding/generation timeouts, one SDK attempt, and 40-second
application deadline remain in force. The SDK owns the HTTPX clients that
receive these transports, so existing SDK client shutdown closes the active
synchronous transports; externally owned HTTPX clients are not injected.

Shutdown attempts generation-client and embedding-client cleanup independently.
If either close fails, the other is still attempted and client references are
cleared. A fixed structured log names only the failed clients, and shutdown
raises a generic error without forwarding provider exception messages or chains.
Failures are reported rather than silently ignored; a failed close cannot
guarantee resource release. Synchronous client close/lock waits can still block,
so process supervision and an external shutdown limit remain necessary.

An explicit HTTPX transport disables automatic proxy discovery. Consequently,
`ipv4` fails configuration/client setup if an HTTP, HTTPS, or ALL proxy is
configured through the environment or operating system, rather than silently
bypassing a required proxy. This conservative check also rejects proxy settings
that might exclude Gemini through NO_PROXY. Use `auto` on proxy-managed networks
until an explicit proxy-compatible transport policy is reviewed.

This integration is verified with the locked `google-genai` 2.30.1 and HTTPX
0.28.1 versions. The policy covers the application's synchronous SDK calls;
moving to async SDK requests or mutual-TLS client certificates requires a
corresponding transport review. It cannot repair DNS outages, IPv4 firewall
blocks, service errors, or credential/quota problems. Review the integration
when upgrading the SDK/HTTPX rather than relying on private internals.

Public references:
[SDK HTTP options](https://googleapis.github.io/python-genai/genai.html#genai.types.HttpOptions)
and [HTTPX transports](https://www.python-httpx.org/advanced/transports/).

Recommended credential-free IPv4 connectivity check, on a direct network with
no proxy configured (a 404 response still confirms working HTTPS):

```sh
curl -q --ipv4 --connect-timeout 3 --max-time 10 \
  --silent --show-error --output /dev/null \
  --write-out 'HTTP %{http_code}; TCP %{time_connect}s; TLS %{time_appconnect}s; total %{time_total}s\n' \
  https://generativelanguage.googleapis.com/
```

`-q` disables curl's user configuration. Do not add API keys, authorization,
or model endpoint paths. This checks connectivity, not model permissions. The
offline transport suite additionally verifies the actual SDK options, source
binding, TLS verification flags/SNI, serialization, and owned-client shutdown
without external network access.

### Deadline behavior

**Provider timeouts and the overall application deadline are separate.** The SDK
passes the timeout to its HTTP transport and supplies a server timeout hint.
Transport phase/inactivity timeouts do not promise a strict wall-clock deadline.
A focused question performs embedding followed by generation, plus local work.
The existing embedding/generation transport limits remain 10/20 seconds by
default, with one attempt. The application adds a monotonic 40-second deadline
covering body admission, validation/worker-pool waiting, routing, lazy client
initialization and lock waits, query embedding, hybrid retrieval, generation,
and response preparation. `/health` and `/ready` are outside this deadline;
their lightweight async handlers do not wait for the provider worker pool.

The synchronous endpoint still runs in Starlette/AnyIO's worker pool. A bounded
ASGI supervisor waits for the operation using `asyncio.wait`, rather than waiting
for cancellation of a blocked thread. It buffers the JSON response until the
operation completes. On expiry it sends the existing sanitized HTTP 504 body
immediately, requests cancellation of the ASGI operation without awaiting it,
and discards any late headers/body. No extra executor or unbounded work queue is
created: every supervised operation first reserves a chat capacity lease.

**HTTP 504 does not guarantee cancellation of a running Gemini request.** A
synchronous call may continue and incur provider charges. Its lease is retained
until both the worker and its ASGI operation have finished, then released exactly
once. Work cancelled before worker admission cannot later start provider calls.
Deadline checks between phases prevent a late embedding result from triggering
generation. While all slots are held by outstanding workers, new chats return
503. Even an ASGI operation that suppresses cancellation keeps its slot until
it exits, so abandoned operations cannot accumulate without bound.

The deadline requires a responsive event loop; it cannot preempt synchronous
event-loop blocking, force-kill Python threads, or guarantee network delivery to
a stalled client. It is not a hard real-time guarantee. Configure ingress
header/connection/upload/request limits too, and supervise worker processes so
permanently stuck provider work can be recovered operationally. This phase does
not restart or manage any running server process.

Admission uses a non-blocking bounded semaphore; saturated requests are rejected
immediately rather than queued. Rate limiting uses connection peer addresses,
monotonic fixed windows, and bounded memory. Attempts count even if later
rejected by validation or concurrency limits. Expired entries are removed;
when the client table is full, new peers receive 503 instead of evicting live
entries and bypassing the limit. Fixed windows permit bursts around a reset.
Body bytes are counted from ASGI receive frames before JSON parsing, including
requests without Content-Length or with a misleading smaller value. Declared
oversized bodies are rejected early. Admission covers upload/parsing too, so
slow uploads occupy slots until the application deadline; ingress limits are
still needed before requests reach the application.

The app never reads `X-Forwarded-For`, `Forwarded`, or similar headers to choose
a rate-limit identity. It uses the ASGI connection peer. Run Uvicorn with
`--no-proxy-headers` unless you have explicitly established trusted proxies;
otherwise the server itself may rewrite the peer before the app receives it.
Behind an untrusted/unconfigured proxy, users share its peer bucket. To enable
forwarding later, trust only known proxy addresses at the server and require
that proxy to replace visitor-supplied forwarding headers. Do not trust `*`.

Concurrency and rate limits are **process-local**, reset on restart, and multiply
with worker/instance count. They are not a global spending cap or distributed
abuse defense. Set provider quotas/billing controls and deployment-wide ingress
limits before exposing the service publicly; distributed peers can each use
their own bucket. No Redis, database, authentication service, or dependency was
added for these controls.

| HTTP status | Meaning |
| --- | --- |
| 400 | Invalid or duplicate Content-Length |
| 413 | Request body exceeds the byte limit |
| 422 | Invalid JSON, message, or unexpected JSON fields |
| 429 | Local peer rate limit reached; `Retry-After` gives remaining window seconds |
| 503 | Chat capacity/client table exhausted, or provider quota reached |
| 504 | Overall chat deadline expired, or embedding/generation transport timed out |
| 502 | Empty, incomplete, blocked, or invalid model output; provider transport failure; SDK API error |
| 500 | Unexpected internal failure |

Provider failures retain the safe body
`{"detail": "The AI assistant could not generate a response."}`.
Local protective rejections also use a `detail` string. Capacity rejections
suggest retrying after one second, a full client table reports its earliest
expiry, and provider quota failures conservatively suggest 60 seconds. These
values are hints; clients should back off and avoid indefinite automatic retries.

Operational JSON logs go to stderr via the `portfolio.api` logger. Each entry
contains a generated request ID, HTTP status, duration in milliseconds, and a
provider failure category when applicable. Chat entries also include
`phase_timings_ms` and `active_phase`. Timing names are fixed:
`request_admission`, `worker_admission`, `query_routing`,
`embedding_client_initialization`, `embedding`, `hybrid_retrieval`,
`generation_client_initialization`, `generation`, and `response_preparation`.
Request admission includes bounded body reading; worker admission includes
validation and waiting for the shared AnyIO worker pool. Nested phase timings
are exclusive: embedding/client setup time is subtracted from hybrid retrieval,
and client initialization is subtracted from its embedding/generation phase.
Total request duration also covers response serialization and response sending.
On expiry, logs capture elapsed phase times and the active phase at response time,
with category `deadline`; SDK transport timeouts retain category `timeout`.
Each HTTP request emits one completion entry. Late worker completion does not
emit a success record for a request that already returned 504.
It does not log visitor messages,
portfolio context, prompts, exception text, keys, or authorization headers.
`X-Request-ID` is generated by the app rather than trusted from the visitor;
it and `Retry-After` are exposed to permitted CORS origins. Disconnects before
the handler starts and cancelled requests are logged as 499. Deployments
should retain these minimal logs and avoid enabling SDK HTTP debug logging.

The offline regression suite exercises body streaming, rate resets, concurrent
admission, provider policies, safe errors, and logging without contacting Gemini:

```sh
.venv/bin/python -B -m unittest discover -s tests -v
```

Compared with Phase 2A, tests now require 422 for extra fields, 504 for provider
timeouts, and 502 for empty/blocked responses. These assertions enforce the new
error policy; successful response schemas and existing test scenarios remain.

---

## Evaluation

The project includes dedicated evaluation scripts for both focused retrieval and query routing.
Retrieval evaluation loads the persistent index explicitly and fails nonzero
with a safe diagnostic if it is unavailable. It never generates document vectors;
running it still makes paid/live query-embedding requests. Router evaluation is
offline. Neither live ingestion nor live retrieval evaluation is part of the
offline unittest command.

### Retrieval Evaluation

Run:

```bash
uv run python -m src.evaluate_retrieval
```

Current result:

```text
Passed: 8/8
Recall@3: 100.00%
```

This means the expected information appears within the top three retrieved chunks for all eight questions in the **current evaluation suite**.

It should not be interpreted as a claim that the retriever is universally 100% accurate.

### Query Router Evaluation

Run:

```bash
uv run python -m src.evaluate_query_router
```

Current result:

```text
Passed: 8/8
Accuracy: 100.00%
```

The current eight-test suite covers both broad project-collection questions and focused technical/project questions.

---

## Project Structure

```text
ai-portfolio-assistant/
|
├── data/
│   └── portfolio.md
|
├── src/
│   ├── __init__.py
│   ├── api.py
│   ├── chunking.py
│   ├── config.py
│   ├── embeddings.py
│   ├── evaluate_query_router.py
│   ├── evaluate_retrieval.py
│   ├── index_store.py
│   ├── ingest.py
│   ├── knowledge.py
│   ├── main.py
│   ├── provider.py
│   ├── query_expansion.py
│   ├── query_router.py
│   ├── reliability.py
│   └── retrieval.py
|
├── .gitignore
├── pyproject.toml
├── uv.lock
└── README.md
```

---

## Tech Stack

**Language**
- Python

**AI / Retrieval**
- Google Gemini
- Gemini Embeddings
- Retrieval-Augmented Generation (RAG)
- BM25
- Cosine Similarity
- Query Expansion
- Query Routing

**Backend**
- FastAPI
- Uvicorn
- Pydantic

**Development**
- uv
- python-dotenv
- Git
- GitHub

**Frontend Integration**
- Next.js
- React
- TypeScript

---

## Local Development

### 1. Clone the repository

```bash
git clone git@github.com:timoajayi/ai-portfolio-assistant.git
cd ai-portfolio-assistant
```

### 2. Install dependencies

Using `uv`:

```bash
uv sync
```

### 3. Supply private process configuration

The verified local backend uses `python -m src.local_development` and reads
`GOOGLE_API_KEY` and `BOT_PROVIDER_SECRET` from its launch-process environment.
Supply values privately; never commit or print them. This runner suppresses
backend dotenv loading. The public development Turnstile site key belongs only
in the Next.js process as `NEXT_PUBLIC_TURNSTILE_SITE_KEY`.

See [secure local development](docs/local-development.md) for one-time private
state/certificate preparation. Reuse existing state; never reinitialize it to
reset allowances. No real credential or operational ledger belongs in Git.

### 4. Generate or supply the index

Supply a reviewed index artifact matching the knowledge source, or run the
explicit ingestion command above with authorized provider credentials. This is
a separate paid-capable step; do not run it as part of offline tests or startup.

### 5. Start the secure local stack

Use the existing private launch environment and state directory. These are
reference commands; do not start duplicate servers or make live requests without
operator authorization.

```sh
.venv/bin/python -B -m src.local_development serve \
  --state "$HOME/.local/state/portfolio-assistant-development" \
  --allow-live-providers
```

The backend listens on `http://127.0.0.1:8001`, with public `/health` and `/ready`.
API documentation is disabled in this authenticated configuration. The separate
Next.js development process listens on `127.0.0.1:3000`; the existing loopback
HTTPS launcher serves the portfolio at **https://localhost:3443**. Use that HTTPS
origin for the chatbot, not the underlying Next.js HTTP port.

See [the complete startup procedure](docs/local-development.md#startup-commands--only-after-explicit-live-provider-authorization)
for the frontend and HTTPS launcher commands. `--session-only` deliberately blocks
all backend chat execution while leaving verification/issuance configured; omit
it only for an authorized live chat test. Legacy `/chat` is denied by default.

A controlled local test completed Cloudflare verification, verified-session
creation, and a Gemini/RAG answer about BundesHost. A separate production answer
and production accounting/emergency-control checks were reported on 2026-12-10;
see the current production status above. This local test is historical local
evidence, not a substitute for the production observation.

---

## Protected staging API

Legacy `/chat` is denied by default, including in local development. The secure
local runner uses authenticated internal routes. For protected staging, explicitly
set `STAGING_AUTH_ENABLED=true` and supply `STAGING_AUTH_TOKEN`
through the deployment platform's runtime secret mechanism. The token must be
43–256 ASCII URL-safe characters (`A-Z`, `a-z`, digits, `_`, `-`). Generate at
least 32 random bytes using Python's `secrets.token_urlsafe(32)` in a trusted
environment and store the result securely. Format validation cannot establish
randomness. An enabled staging configuration with a missing/invalid token fails
before the application starts. The real local `.env` is not needed in the image.

All HTTP routes except `GET`/`HEAD` on `/health` and `/ready` require exactly one
`Authorization: Bearer <token>` header in staging. This default-deny middleware
also protects `/chat/` and future HTTP endpoints. Missing, malformed, duplicate,
or incorrect credentials return `401` with `{"detail":"Unauthorized."}` before
provider admission, body processing, or client initialization. Token comparison
uses `secrets.compare_digest`. Query/body credentials and cookies are not used.
CORS preflight requests can complete without authentication but cannot invoke
provider operations. Documentation routes `/docs`, `/redoc`, and `/openapi.json`
are not registered in staging; local development retains them. Unauthenticated
requests to non-health paths, including disabled documentation paths, return 401;
authenticated requests to disabled paths return 404.

Use a trusted CLI/API client over HTTPS initially. Never put a staging token in
`NEXT_PUBLIC_*`, browser JavaScript, URLs, request bodies, source control, logs,
Docker build arguments, or shared request collections. Avoid shell history and
command-line exposure when supplying it. A browser integration requires a
trusted server-side component that authenticates tester sessions, checks CSRF
and origin requirements, applies limits, and adds the backend token server-side.
An unauthenticated forwarding endpoint would expose paid calls again. A shared
token has no individual attribution: restrict distribution and rotate it on
leakage or tester offboarding. New token values require a process restart.

Set `FRONTEND_ORIGINS` to an empty value for CLI-only staging, or an explicit
comma-separated HTTP(S) origin allowlist. When omitted in staging it defaults
to empty. Wildcards, credentials, paths, queries, fragments, and malformed ports
are rejected. The local origins in `.env.example` must be explicitly replaced
or cleared for staging. Staging CORS allows only GET/POST, Authorization and
Content-Type headers, and does not enable credentialed cookies. CORS is browser
policy, not authentication: a valid token holder can use a non-browser client.

| Setting | Default | Meaning |
| --- | --- | --- |
| `STAGING_AUTH_ENABLED` | `false` | Explicit `true`/`false`; protected mode is opt-in |
| `STAGING_AUTH_TOKEN` | empty | Required runtime secret when protected mode is enabled |
| `STAGING_BUDGET_REQUESTS` | `10` | Positive aggregate authenticated attempts per window |
| `STAGING_BUDGET_WINDOW_SECONDS` | `60` | Positive fixed-window duration in monotonic seconds |

The aggregate budget is active only in protected mode and independent of peer
IP or forwarding headers. It has one fixed identity and bounded memory. Exhaustion
returns 429 with a rounded-up `Retry-After`. Authentication failures and health
checks do not consume it. Other authenticated HTTP attempts count conservatively,
including invalid requests, unknown routes, redirects and provider failures;
following `/chat/` to `/chat` consumes two attempts, so prefer `/chat` directly.
Existing peer rate limits, body limits, non-blocking concurrency leases and the
40-second chat deadline remain in effect. A 504 does not cancel an already-running
Gemini request; its concurrency slot remains held until the worker actually exits.
Future endpoints inherit authentication/budget protection, but must separately
use appropriate body, concurrency and deadline protections if they perform paid work.

This budget is process-local, resets on restart, permits fixed-window boundary
bursts, and multiplies across workers, instances or overlapping deployments. It
is not a hard monetary spending cap. Start with one instance/worker and retain
provider quotas, staging spend controls, billing alerts and operator access
restrictions. Keep `--no-proxy-headers` until proxy trust is explicitly reviewed;
Render callers may otherwise share a peer bucket. Runtime isolation and the
residual CVE dispositions remain separate deployment requirements.

Validation errors now use allowlisted generic messages/locations and omit input,
context, and attacker-controlled field names in both local and protected modes.
Operational logs retain status/request IDs and sanitized timing metadata; they
never include Authorization headers, tokens, visitor messages, or provider text.

Verify staging with offline tests first. Health/readiness checks require no token
and never call Gemini. A valid `/chat` request can incur provider charges and
requires separate live-test authorization. No images or resources are published
by enabling these settings in local tests.

## Persistent Gemini usage protection

Paid operations now require an existing, validated SQLite ledger. This supplements
bearer authentication, peer limits, the staging aggregate budget, request/body
validation, provider timeouts and existing concurrency leases. Nothing in ledger
initialization deploys a service or enables public chat. Deployment must still set
`STAGING_AUTH_ENABLED=true`; never expose the unauthenticated local-development
mode. The new ledger is disabled when initialized, regardless of authentication.

| Setting | Default | Meaning |
| --- | --- | --- |
| `USAGE_LEDGER_PATH` | `/var/lib/ai-portfolio-assistant/usage.sqlite3` | Absolute path outside application and RAG index directories |
| `USAGE_DAILY_LIMIT` | `100` | Provisional UTC daily admissions |
| `USAGE_MONTHLY_LIMIT` | `1000` | Provisional UTC monthly admissions |
| `USAGE_MAX_CONCURRENT` | `2` | Durable in-flight admissions; capped further by `CHAT_MAX_CONCURRENT` |
| `USAGE_SQLITE_BUSY_MS` | `250` | Maximum SQLite busy wait, integer 1–2000 milliseconds |

The schema has a version (`PRAGMA user_version=1`), a singleton `control` row
containing the emergency state and accounting-date watermark, `periods` rows
containing UTC day/month admission and provider-attempt counters, and `active`
reservation rows. It stores no visitor messages, prompts, response text, API keys,
bearer tokens, or token contents. SQL uses fixed statements and bound parameters;
no FTS5 or SQLite session/changeset processing is used.

Admission uses `BEGIN IMMEDIATE`, checks both allowances and the shared in-flight
count, and increments both period counters in one committed transaction. Full
synchronous commits precede paid work; the connection is closed before any
provider call. Concurrent threads/processes on the same supported local filesystem
cannot each claim the final allowance. A clock moving to an earlier UTC day fails
closed; future periods use new rows without resetting historical counters.
Accounting belongs to the admission's UTC day/month even if work crosses midnight.

The validated `/chat` worker reserves once, before routing can reach the first
embedding request. A reservation permits at most one query embedding and one
generation attempt. `paid_call` also checks the durable emergency state and records
an attempt before each SDK operation. It checks the existing application deadline
again after database waiting. All current embedding, generation, interactive CLI,
evaluation and ingestion call paths use this gate. A standalone embedding or CLI
generation consumes one admission of its own; document ingestion therefore consumes
one admission per chunk, rather than bypassing chat limits. New provider paths must
use the same gate. SDK retries and automatic generation continuation remain disabled.

An **admission** is a conservative reserved work unit, not a completed answer.
Provider-operation counters count authorized attempts (which might fail before
network transmission), not confirmed billable requests. Broad project lists may
need no embedding. Input/output/thinking tokens and actual monetary cost are
different units: these limits are not exact financial spending caps. Retain
provider quotas, spend controls, authentication and monitoring. All processes
sharing the ledger must use the same approved limit configuration.

Daily/monthly reservations are never refunded after failures, timeouts, cancelled
requests, or uncertain outcomes. A 504 does not release a durable concurrency slot
while its synchronous worker is still running. Normal worker completion releases
only the in-flight row, not spent counters. Release/storage failures leave a slot
reserved and prevent further over-admission. Crashed-worker rows have no automatic
expiry: conservative operator recovery is necessary. Budget exhaustion returns
sanitized 429; disabled, busy, missing/corrupt/unwritable storage, invalid schemas,
and exhausted durable concurrency return sanitized 503. Public `/health` and
`/ready` retain their existing behavior; readiness checks the index, not paid
provider or ledger availability. Structured request logs include fixed usage
failure categories, never database paths, SQL exceptions, or credentials.

Every ledger transaction validates its supported schema version, table/column metadata,
primary-key indexes, types, defaults, NOT NULL and CHECK constraints. Supported
DDL is compared as tokens, ignoring formatting, comments and identifier case;
unexpected tables, indexes, triggers, foreign keys or schema changes are rejected.
Existing invalid storage is never recreated or repaired automatically.

Validation also checks integer, nonnegative counters, canonical UTC period and
reservation identifiers, daily/monthly accounting totals, the admission-date
watermark, and active reservations against their cumulative counters. Lowering
configured limits does not invalidate previously admitted work. SQLite integrity
and accounting validation run inside the same transaction as admission, so a
concurrent writer cannot change the checked state before the reservation.

SQL work per transaction is bounded to 1,000,000 virtual-machine steps, including
integrity checks and historical accounting validation. Exceeding this resource
budget fails closed without spending or resetting counters. Large valid ledgers
may eventually need a reviewed validation-budget or storage-design change; do
not delete accounting history to bypass the guard. This bounds SQL execution
work, not filesystem I/O latency or a wall-clock deadline.

`/health` indicates process liveness; `/ready` indicates index/application
readiness. Neither establishes paid-chat availability. A separate operator-facing
paid-chat availability check is recommended for ledger validity, emergency state,
remaining allowances and capacity, without contacting Gemini or revealing counts
publicly. Intentional emergency disable and budget exhaustion should not trigger
crash recovery or restart loops. These endpoint semantics are unchanged.

### Authorized operator procedure

Provision a private persistent directory, owned by the backend UID (10001 in the
image), before initialization. The directory must be writable for SQLite rollback
journals; the database is created with mode 0600. Do not place it under `/app`,
`data/index`, a temporary filesystem, or a release artifact. No `.env` file is read
by these operator commands; supply the absolute path explicitly:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 init
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 status
```

Initialization exclusively creates a new database and starts disabled. It refuses
to overwrite an existing file. Runtime opens with `mode=rw`: missing or invalid
storage never silently produces a fresh budget. Do not automate reinitialization
on startup. After authorized review of authentication, quotas and storage only:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 enable
```

Emergency disable is durable, atomic and requires no provider credential:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 disable
```

There is no HTTP admin endpoint. Disable prevents admissions and SDK operations
authorized after its commit; it cannot recall an already-authorized/in-flight
provider call. Revoke provider credentials or stop the service when immediate
external containment is required. Treat operator command failure as unresolved
and verify status. Do not print environment variables or pass credentials in URLs.

After disabling, stop **all** worker processes and verify no workers remain before
clearing abandoned in-flight reservations:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 clear-inflight --confirm-workers-stopped
```

Recovery requires the disabled state and explicit operator confirmation. It
removes in-flight rows only and never refunds counters. The confirmation is an
operator assertion, not automatic proof that workers stopped. Re-enable only
after recovery and a review of uncertain charges. Never delete the database or
restore an older counter snapshot to regain allowance.

### Deployment requirements and limitations

This supports **one backend instance** with a durable local filesystem; multiple
local processes can share that file with identical limits. Storage persistence is
an operator/deployment requirement, not inferred from a pathname. Render's default
ephemeral filesystem does not satisfy it: provision and verify a persistent mount
separate from the read-only code/index, including ownership, journal access,
backup/recovery and restart/redeploy survival. Do not bake any database into the
Docker image. The allowlisted context includes ledger code, never runtime state.

Do not deploy independent SQLite files across replicas or assume network-mounted
SQLite provides reliable locking. Multiple independent backend instances require
a shared transactional database/admission service and coordinated recovery;
otherwise global limits multiply. Old backups, deleted storage, forward clock
changes, operator mistakes and host/root compromise remain risks. A restored or
replaced ledger needs reconciliation before paid work is enabled. Schema upgrades
require explicit operator-reviewed migration. Normal startup never repairs or
migrates. The sole startup exception is the explicit one-time
`LEDGER_BOOTSTRAP_ONCE=true` recovery described in
[`production-integration.md`](docs/production-integration.md): it applies only to
a fully validated, emergency-disabled, unmarked schema 1–5 ledger, migrates a
consistent working copy, retains the original snapshot, and fails closed on any
ambiguous state.

### Version 2 migration and internal session storage

Version 1 retains the original `control`, `periods` and `active` tables. New
initialization still creates a disabled version 1 ledger. Runtime continues to
validate and support complete version 1 ledgers for existing paid usage; session
methods require version 2. Neither startup nor HTTP requests upgrade storage.
Partial upgrades, unsupported versions and altered constraints fail closed.

Version 2 adds `sessions` and `session_events` without changing existing tables:

- Sessions have an internal UUID4 identifier, a unique 32-byte SHA-256 token
  digest, creation and absolute expiry timestamps, and revoked/verified flags.
  Raw bearer tokens, conversations, fingerprints and provider credentials are
  never accepted as session-record fields. Digest generation from a future
  cryptographically random token is the responsibility of a future trusted
  issuance component; this phase does not generate public tokens.
- Events have a UUID4 identifier, a foreign key to the session, and an admission
  timestamp. An index on `(session_id, admitted_at, id)` supports future atomic
  rolling-window accounting. The expiry index supports bounded cleanup.
- UTC timestamps are integer Unix seconds. Expiry is exclusive. Session/event
  identities, timestamp ranges, flags, lifetime relationships, digest types,
  unique constraints, foreign keys and required indexes are validated. Foreign
  key enforcement is enabled on every application connection.

**Do not migrate while any application workers are active.** The confirmation
flag is an operator assertion, not proof that processes stopped. The operator
procedure is:

1. Disable paid operations with the existing `usage_admin disable` command.
2. Stop and independently verify the shutdown of **all** backend workers,
   including timed-out requests whose underlying workers may still run.
3. Take a private, consistent backup using SQLite's backup API or SQLite CLI
   `.backup`, verify it opens and validates, and record the schema version and
   accounting state. Retain any recovery material outside release artifacts.
   Do not copy a live SQLite file while ignoring its journal or WAL.
4. Run the explicit migration against the persistent database:

   ```sh
   python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 migrate-v2 --confirm-workers-stopped
   ```

5. Verify operator status and accounting preservation before starting workers.
   Migration leaves paid usage disabled. Review existing authentication, quotas
   and recovery prerequisites before any separate decision to enable it.

The migration validates version 1 and all accounting invariants under one
`BEGIN IMMEDIATE` transaction, requires disabled state, adds the new schema,
sets `user_version=2`, and validates the complete result before commit. Counters,
emergency state and active reservations are preserved. Abandoned reservations
still require the separate authorized recovery procedure; migration never clears
them. Any SQL, validation or commit failure rolls back. Do not retry by deleting
or reinitializing storage. Investigate a failed command while usage stays
disabled. No down-migration is provided. Restoring a backup requires all workers
stopped and reconciliation of subsequent activity; an older snapshot must never
be used to refund admissions.

Internal `UsageLedger` methods create records, look up an unexpired/non-revoked
record by digest, revoke a record, record an event, and inspect bounded recent
events. Lookup exposes verification status and is **not authorization**; event
recording additionally requires a verified session and checks its lifetime and
revocation atomically. A recent-events result is capped at 1,000 records and must
not be used as an exact rolling-limit count. Future admission logic must check
and reserve atomically in the same database transaction. These methods neither
admit Gemini operations nor replace bearer authentication or global budgets.
There are no session HTTP endpoints, cookies, or public-chat changes.

Cleanup is never run during paid admission or startup. Begin with a provisional
24-hour retention after absolute expiry, review operational/privacy needs, and
schedule explicit disabled maintenance with all workers stopped:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 cleanup-sessions --confirm-workers-stopped --retention-seconds 86400 --limit 100
```

Each call removes at most the configured batch of expired sessions and cascades
only their events. It never changes global counters or active chat reservations
and never refunds admissions. Retention accepts 0–31,536,000 seconds; batches
accept 1–1,000 records. Inspect status and repeat explicitly if needed. Revoked
but unexpired records remain until their absolute expiry plus retention. Secure
backup retention must also be managed; SQL deletion does not guarantee forensic
erasure. Monitor storage growth: the existing SQL validation-work budget also
applies to sessions/events, and excessive history fails closed rather than being
silently skipped. Cleanup cannot bypass validation of corrupt or oversized
storage; such cases require a reviewed offline recovery/design change.

The same single-persistent-instance assumptions apply to version 2. Multiple
local processes may share the file; replicas with separate files do not share
budgets or session state. Do not assume network filesystem locking is safe.
Multi-instance deployment needs a shared transactional store and coordinated
migration/maintenance. No operational database is migrated by tests.

### Internal anonymous session issuance (disabled by default)

`POST /internal/sessions` is a **trusted gateway/operator-only** endpoint, not an
anonymous browser API. It accepts exactly an empty JSON object (`{}`), requires
the existing backend bearer credential, and returns HTTP 201 with only `token`
and `expires_at` (UTC Unix seconds). The token is created with
`secrets.token_urlsafe(32)` (256 random bits); only its SHA-256 digest is stored.
There is no token recovery endpoint: losing a response does not refund issuance
or reveal the previous token. Do not retry automatically after an uncertain
result. No cookies are set and `/chat` authentication is unchanged. A session
token is not a backend bearer credential and cannot invoke paid chat.

All responses on this route carry `Cache-Control: no-store`. Tokens are never
put in URLs, response headers, request logs or database error messages. Request
bodies are limited to 256 bytes while reading, regardless of Content-Length,
with a five-second upload deadline. Unknown fields, client-chosen tokens, IDs,
expirations, verification claims and query strings are rejected. Requests with
an `Origin` header are rejected: a trusted server-to-server gateway must hold
the backend credential privately, omit browser Origin forwarding, and never
expose its credential or these token responses through a public proxy. Existing
explicit staging CORS restrictions still apply. Configure gateway/APM logging
to omit Authorization and issuance response bodies; application code cannot
control logging performed by other infrastructure.

Configuration (ordinary settings; the existing `STAGING_AUTH_TOKEN` is secret):

| Setting | Default | Supported range / condition |
| --- | --- | --- |
| `SESSION_ISSUANCE_ENABLED` | `false` | Explicit `true` requires valid enabled staging bearer authentication |
| `SESSION_LIFETIME_SECONDS` | `14400` | 1–86400; absolute lifetime, never sliding |
| `SESSION_ISSUANCE_MINUTE_LIMIT` | `10` | 1–10000 issuances in the preceding 60 seconds |
| `SESSION_ISSUANCE_DAY_LIMIT` | `100` | 1–10000 issuances in the preceding 86400 seconds |
| `SESSION_MAX_LIVE` | `500` | 1–10000 unexpired, non-revoked sessions, including existing records |

Missing enable configuration disables the route (404). Invalid configuration
fails startup without echoing supplied values; it never falls back to enabled
issuance. These thresholds are provisional, not approved production limits.
The existing process-local authenticated request budget also applies and can
reject earlier; it supplements, rather than replaces, durable issuance limits.
No forwarding header, cookie, browser identity or IP is used for these limits.

Version 3 is required for issuance. It adds a separate `issuance_control` table
and `issuance_events` audit table with a time index, preserving all version 2
records. Audit rows deliberately have no cascading session foreign key so
revocation or session cleanup cannot reset rolling allowances. Timestamps and
identifiers, the singleton shutdown control, watermark and supported schema
constraints/indexes are strictly validated. Clock rollback behind the last
issuance fails closed. Periods are `(now-window, now]`; requests at exactly the
window boundary no longer count. Live-session checks, rolling counts and both
new inserts occur under the same bounded `BEGIN IMMEDIATE` transaction, with no
network work inside it. No Gemini counters, provider-attempt counts, active chat
reservations or paid shutdown state are changed by issuance.

For a reviewed version 2 database, first disable paid operations, stop and
independently verify **all** workers are stopped, take and verify a consistent
private backup, and follow the migration safeguards above. Then an authorized
operator may run:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 migrate-v3 --confirm-workers-stopped
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 issuance-status
```

Migration validates version 2 before and version 3 after its changes, and rolls
back on failure. It preserves session records, usage accounting, active
reservations and paid shutdown state, and starts the **independent issuance
control disabled**. Versions 1 and 2 remain supported for their existing
operations; neither requests nor startup migrate them. Do not restore old
snapshots or delete audit rows to regain allowance.

Emergency issuance shutdown is durable and requires no Gemini credentials:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 disable-issuance
```

`enable-issuance` is a separate authorized operator action, refused while the
paid shutdown control is disabled. It is insufficient by itself: the explicit
configuration and bearer authentication must also permit issuance. Paid
emergency disable always blocks issuance, even if its independent control is
enabled. Disabling issuance alone does not alter paid controls or existing
session records. Like paid shutdown, it blocks operations authorized after its
commit; it cannot retract an already-committed response. Disabled state survives
restarts. There is no HTTP administration endpoint.

New sessions are always **unverified**. They cannot record admission events,
and session credentials are not accepted by `/chat`. Future trusted bot
verification must validate provider evidence server-side and bind successful
verification to the stored session before any future atomic paid admission.
No fake verification, trusted visitor-IP assumption or public chat activation
is implemented here. Until those controls and gateway abuse protections are
reviewed, keep issuance disabled and do not expose it directly to visitors.

Durable limits assume one persistent backend instance (or local workers sharing
the same SQLite file and approved limits). Separate replicas multiply limits;
ephemeral storage loses them. Issuance audit rows are retained and are **not**
removed by session cleanup. Monitor growth: the existing validation-work guard
fails closed on oversized history. A future reviewed retention migration must
preserve shutdown, clock and rolling-window guarantees; no audit pruning or
automatic repair is introduced here. Forward clock changes, privileged storage
tampering, stolen gateway credentials and old-backup restores remain risks.

SQLite's configured busy wait bounds lock contention, not a stalled filesystem
syscall. Existing HTTP deadlines still supervise chat workers; storage/worker
failures can reduce availability deliberately. Budget counters grow by accounting
period, not by message; active rows are bounded by concurrency in normal operation.
No Docker build, provider request or cloud action is required for the offline suite.

### Internal atomic session admission adapter (disabled by default)

`src.session_admission.admitted_session(settings, scope)` is an internal worker
context manager, **not an HTTP endpoint**. No existing route calls it; `/chat`
keeps its existing gateway/global-ledger behavior and successful response schema.
There is no anonymous public chat, browser cookie or frontend integration.
Enabling the adapter configuration alone does not expose any session route.

The explicit trusted contract is a POST HTTP ASGI scope containing exactly one
`Authorization: Bearer <gateway credential>` header and exactly one
`X-Portfolio-Session: <session token>` header. The session token must be the
canonical, unpadded base64url encoding of 32 random bytes (43 characters).
Duplicate, comma-combined, malformed, unknown or missing credentials fail closed.
Cookie/query identities and caller-supplied IDs, verification/expiration claims
are not used. Query strings and browser Origin headers are rejected. Forwarding
headers are not trusted or used for identity. A future gateway must hold the
backend credential server-side and avoid logging either sensitive header.

Configuration:

| Setting | Default | Condition |
| --- | --- | --- |
| `SESSION_ADMISSION_ENABLED` | `false` | Explicit valid boolean; true requires enabled staging bearer authentication |
| `SESSION_ADMISSION_MINUTE_LIMIT` | `3` | 1–10000 admitted chats per rolling 60 seconds |
| `SESSION_ADMISSION_HOUR_LIMIT` | `12` | 1–10000 admitted chats per rolling 3600 seconds |

Missing enable configuration disables the adapter. Invalid flags or limits fail
configuration validation without echoing their supplied values. Limits are
provisional. Neither issuance enable nor any session header enables admission.
Sessions issued in this phase remain unverified, so they cannot use this path.
There is no production verification shortcut or operator HTTP verification API.

The existing version 3 schema is sufficient: no migration, table or index change
is made. `UsageLedger.reserve_session` opens one bounded `BEGIN IMMEDIATE`
transaction, validates the complete schema/accounting state, checks global
emergency disable, validates the stored verified/non-revoked session and absolute
expiry, and checks both indexed rolling windows. It then uses the same global
reservation logic as ordinary chat for UTC daily/monthly quotas, durable
concurrency, the admission clock watermark and counter increments. A session
event is inserted before the same transaction commits. Its event ID is the new
global reservation ID. Any failure rolls back all changes: global rejection
creates no session admission and session rejection spends no global allowance.

Window membership is `(now-window, now]`. Admission uses a single UTC second for
both session windows and global period identifiers. A clock rollback behind the
session's latest event fails closed. Existing session events also count, making
limits conservative. Restart and multiple local workers sharing the same file
do not reset allowances; different sessions still compete for global capacity.

After commit, the adapter installs the existing paid-operation context. Query
embedding and generation attempts continue through `paid_call`, with durable
attempt accounting, emergency checks and existing deadline diagnostics. No SQLite
transaction is held during a provider operation. Exit releases only durable
concurrency; session/global admission counters and attempt counters are never
refunded after provider errors, timeouts or uncertain results.

Expiration/revocation is checked at admission, under the same write lock as
accounting. A racing revocation either commits first and denies admission, or
commits after an already-admitted operation. Expiration, revocation or authorized
session cleanup does not cancel, refund or invalidate a committed reservation.
Its remaining provider attempts may proceed, subject to existing global
emergency/deadline checks. Global emergency disable blocks subsequent attempts;
it cannot recall an already-running provider call. New admissions always recheck
session state. Cleanup never releases active global reservations. Deleting an
expired session also deletes its events, but the unknown/expired identity cannot
admit again and global counters remain spent. Trusted operators must not recreate
old identities or restore older snapshots to regain allowance.

This adapter must be entered inside the actual synchronous worker and retained
until that worker exits, including after an HTTP deadline response. It checks
available diagnostics before admission; `paid_call` continues enforcing them.
It does not create an HTTP deadline supervisor or process-local worker lease by
itself. Any future internal route must explicitly preserve existing JSON/body
validation, rate limits, non-blocking concurrency admission, deadline supervision,
sanitized responses and worker-owned cleanup. No such route is added here.

Remaining work includes real server-side bot-verification evidence bound to a
session, a reviewed gateway route, and independently established trusted visitor
identity before any IP-based control. Hosting must provide private gateway
secrets, HTTPS and persistent local SQLite storage. Separate-instance replicas
require shared transactional storage; separate files multiply limits. Full
validation retains the SQL work guard and can fail closed on excessive history.
Forward clock jumps, privileged tampering, unsafe recovery and old backups remain
operational risks. No public activation instructions are provided by this phase.

### Durable trusted-IP engine (internal only, disabled by default)

`src.ip_admission.admitted_identity(settings, scope, identity)` supplements the
existing session adapter with durable per-identity limits. It is not an HTTP
route. No handler creates a trusted IP or calls this adapter; `/chat`, issuance,
browser behavior and public access remain unchanged. An ordinary HTTP caller
cannot select an identity through headers, cookies or JSON. Do not integrate
this path until hosting-specific proxy trust and a gateway route are reviewed.

The third argument must be a `TrustedIP` object constructed by trusted server
code **after independently establishing the visitor identity**. This type is an
internal trust contract, not cryptographic proof that an input was trustworthy.
The constructor validates an IP literal; it cannot establish proxy authenticity.
No code reads X-Forwarded-For, X-Real-IP, CF-Connecting-IP or other client-selected
identity headers. Existing gateway bearer and verified-session authentication
remain mandatory. Missing identity or key fails closed without falling back to
session-only or global-only admission on this path. The older session-only
adapter remains a separate internal interface, not an HTTP fallback.

Normalization uses Python `ipaddress`: IPv4 and IPv6 literals only, no ports,
CIDRs, scope/zone identifiers, whitespace, ambiguous leading-zero IPv4 or lists.
IPv6 spelling/case aliases normalize to packed address bytes; IPv4-mapped IPv6
normalizes to IPv4. Exact IPv6 addresses are counted, not subnets or fingerprints.
IP changes can evade per-address limits, while shared NATs can produce false
positives. Session/global limits remain necessary.

Privacy uses HMAC-SHA256 with a domain separator over family and normalized
packed address. Only the 32-byte pseudonym, admission timestamp and internal
event identifier are persisted. IP objects have a redacted representation; raw
addresses are not logged or included in errors. Raw addresses and packed bytes
exist transiently in trusted process memory. These pseudonyms are still linkable
visitor data, not anonymization. A compromised key permits IP guessing, especially
over the small IPv4 space. Keep the key separate from database backups.

| Setting | Default | Requirements |
| --- | --- | --- |
| `IP_ADMISSION_ENABLED` | `false` | Valid explicit boolean; true requires enabled session admission and staging authentication |
| `IP_RATE_HMAC_KEY` | unset | Secret: exactly 32 cryptographically random bytes, encoded as 43 canonical unpadded base64url characters |
| `IP_ADMISSION_MINUTE_LIMIT` | `10` | 1–10000 admitted chats per rolling 60 seconds |
| `IP_ADMISSION_DAY_LIMIT` | `60` | 1–10000 admitted chats per rolling 86400 seconds |

Provision the secret through an operator secret manager/runtime environment, not
Git, command arguments, images, URLs or browser source. Length validation cannot
prove key entropy: operators must use a cryptographic random generator. Missing
or invalid keys deny the enabled path; invalid supplied configuration fails
startup without echoing secrets. The settings representation hides the key.
Limits are provisional and are not monetary caps or production-approved values.

Version 4 adds `ip_control` (a singleton key check and admission clock watermark)
and `ip_events` (UUID4 ID, HMAC identity, UTC admission time), indexed by
`(identity, admitted_at, id)`. There is deliberately no session foreign key:
session deletion/expiration, cookie deletion, and cleanup cannot reset IP limits.
All supported tables, constraints, types, keys, indexes and accounting state
remain strictly validated; missing/partial/corrupt storage is never recreated.
The release-context allowlist includes the new source modules, never a ledger
or secret. No image build or deployment is required for this phase.

Migration requires a complete valid version 3 database, durable paid shutdown,
all workers stopped and independently verified, and a verified consistent backup
following the existing maintenance procedure. The operator must supply the
chosen `IP_RATE_HMAC_KEY` privately in the process environment. The CLI never
loads `.env`. The explicit command is:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 migrate-v4 --confirm-workers-stopped
```

Migration validates version 3, installs the extra schema transactionally, records
only a domain-separated HMAC key check, sets version 4, and validates before
commit. Failure rolls back. Existing counters, sessions, session/issuance history,
emergency controls and active reservations are preserved. No admission is enabled
by migration. Versions 1–3 remain supported for existing functions, but the
identity-aware path requires version 4. Neither requests nor startup migrate it.

Session validity and both session windows, identity windows, global daily/monthly
budgets, and durable concurrency are checked under the **same** bounded
`BEGIN IMMEDIATE` transaction. Success inserts session and IP events with the
global reservation ID and commits once. Any failure rolls back all writes.
Windows are exactly `(now-window, now]`, including the rolling 24-hour limit;
calendar midnight does not reset it. All workers sharing the file see the same
allowances. Timestamps use UTC integer seconds; boundaries are evaluated at that
resolution. Clock rollback behind the last identity admission fails closed.
No transaction remains open during embedding/generation. Provider attempts,
deadline checks, global emergency disable and no-refund rules remain in force.
Expiration/revocation after a committed admission has the same semantics as the
session adapter: it cannot refund or recall already-admitted work.

Changing the configured key fails the stored key check; it cannot silently
create fresh budgets. Transparent key rotation is **not implemented** because
old HMAC identities cannot be re-keyed without raw addresses. A future reviewed
rotation design must enforce overlapping old/new windows or stop admissions for
at least the longest window and use an explicit maintenance migration preserving
history and clock safeguards. Until then retain the same protected key; suspected
compromise requires emergency shutdown and reviewed recovery. Never edit the key
check, delete events or restore old counters to bypass a mismatch.

No IP event pruning is implemented. Retain accounting for at least the full
24-hour window; deleting sessions never prunes these rows. Limit backup access
and retention as well. Monitor growth: existing full validation and its SQL-work
guard can eventually fail closed on excessive history. A reviewed bounded
retention operation preserving the clock watermark and rolling-window guarantees
is needed before sustained high-volume deployment. Ordinary SQL deletion would
not guarantee forensic erasure from backups/journals.

Hosting remains responsible for private secrets, HTTPS, a persistent filesystem,
safe recovery and an independently justified identity source/proxy chain.
Separate SQLite files across replicas multiply limits; multiple instances need
shared transactional storage. These engine tests establish no production proxy
trust. HTTP integration and real bot verification were implemented and exercised
in the verified production path; these tests alone still do not establish provider
proxy guarantees or behavior under untested ingress changes.

### Historical implementation milestone: backend bot verification

`POST /internal/verified-sessions` is a separate internal server-to-server route.
It requires existing staging bearer authentication, explicit bot verification
enablement and enabled session issuance configuration. No browser access, CORS
permission, cookies, frontend integration or public chat is added. The old
`POST /internal/sessions` still issues unverified sessions with its original
contract; `/chat` and the session/IP admission adapters retain their behavior.
Neither an unverified session nor a browser `verified=true` claim can access
verified-session admission.

The new request is exactly `{"proof":"<opaque provider token>"}`. Bodies are
limited to 4096 bytes while streaming, with a five-second upload deadline and
strict JSON content type/UTF-8 parsing. Duplicate fields, malformed JSON, extra
fields, query parameters, Origin headers, compressed bodies and ambiguous
content lengths are rejected. Proofs must contain 1–2048 printable non-whitespace
ASCII characters. No client IDs, expiry, verification flags or forwarded-IP
identity are accepted. The route is hidden from OpenAPI. A boundary outside CORS
also denies browser preflight permission for this route.

Configuration (all new paths remain off unless explicitly configured):

| Setting | Default | Policy |
| --- | --- | --- |
| `BOT_VERIFICATION_ENABLED` | `false` | True requires valid staging authentication and session issuance configuration |
| `BOT_PROVIDER_SECRET` | unset | Server-only secret; required when enabled, excluded from settings representations |
| `BOT_ALLOWED_HOSTNAMES` | empty | Explicit comma-separated canonical DNS hostnames; no wildcards, URLs or ports |
| `BOT_EXPECTED_ACTION` | `portfolio_session` | Fixed expected action, never taken from the request |
| `BOT_MAX_AGE_SECONDS` | `300` | 1–300; provisional local age policy |
| `BOT_TIMEOUT_SECONDS` | `5` | 0.01–10; overall asynchronous provider-operation deadline |
| `BOT_ATTEMPTS_MINUTE` | `10` | 1–1000 durable proof claims per rolling 60 seconds |
| `BOT_ATTEMPTS_DAY` | `100` | 1–1000 durable proof claims per rolling 86400 seconds |
| `BOT_MAX_CONCURRENT` | `2` | 1–4 local operations and durable pending claims across workers sharing the ledger |

No real credentials or environment values are supplied by this phase. Missing
required configuration fails closed; disabled construction creates no provider
client and performs no network work. Existing global paid and independent
issuance emergency shutdowns both block verification claims and finalization.

`src/bot_verification.py` isolates the provisional Cloudflare Turnstile protocol.
The adapter uses the fixed HTTPS Siteverify endpoint with certificate validation,
no environment proxies, no redirects and zero retries. HTTPX connection/read/write
timeouts are two seconds (pool wait 0.1 seconds); the additional overall deadline
covers response streaming and parsing. Response bodies are capped at 8192 bytes,
without trusting Content-Length. The request explicitly sends `Accept-Encoding:
identity`; unsolicited compressed responses remain rejected. HTTP clients
close after each operation. Tests inject `httpx.MockTransport` and block external
network access.

Acceptance requires explicit boolean success, an exactly allowlisted hostname,
the configured action, a UTC `challenge_ts` within the configured age (inclusive
boundary, no future timestamps), and no provider-reported errors. Missing,
duplicate, malformed, non-finite or unexpected JSON fields are rejected. The only
optional response fields accepted are empty `error-codes`, bounded string
`cdata`, and an informational `metadata` object. Neither cdata nor metadata is
trusted as authorization; metadata is never persisted or logged. The adapter has
been checked against official provider documentation and verified in one
controlled local test. Review future provider changes, current terms, and privacy
requirements before production use. A successful challenge
is an anti-automation signal, not proof of a unique human.

#### Version 5 replay ledger and migration

Version 5 adds `verification_claims`, indexed by creation time, with:

- A unique SHA-256 proof digest (primary key); raw proof tokens are never stored.
- A unique server-generated request UUID and digest binding to the authenticated
  gateway credential. The request ID is not supplied by the browser.
- UTC creation time and one of `pending`, `failed`, or `issued`.
- A session digest only for issued claims. No provider secret or response body.

Strict schema metadata/DDL/index checks, physical integrity checks and accounting
validation extend to these records. Claims deliberately have no cascading session
foreign key: cleanup cannot make a used proof reusable. Initialization remains
version 1; supported older versions remain usable for existing operations.
Verified issuance requires version 5. Startup and HTTP never migrate or recreate
storage.

For an existing version 4 ledger, follow the existing private consistent-backup
procedure, durably disable paid operations, stop and independently verify **all**
backend workers have stopped, then use the explicit operator command:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 migrate-v5 --confirm-workers-stopped
```

The migration needs no provider or Gemini credentials and never loads `.env`.
It validates version 4, adds the schema and version marker in one transaction,
validates version 5, and commits. Failure rolls back. Global budgets, session/IP
records, issuance history, both emergency states and active reservations are
preserved. Migration does not enable verification or paid usage. No automatic
down-migration exists; never restore old counters or proof history to regain
allowances.

#### Issuance lifecycle and failure handling

After authentication and bounded request validation, the service acquires a
non-blocking process-local verification slot. A short SQLite transaction validates
storage, shutdown controls and issuance availability, enforces durable attempt
windows/pending capacity, and inserts a unique pending claim. It commits **before**
contacting the provider. All workers sharing the file enforce the same limits;
ordinary requests never wait in an unbounded verification queue.

Following successful provider validation, a second transaction rechecks claim
ownership/state, proof age, shutdown controls and all issuance/live-session limits.
It atomically creates a verified session, records issuance, and marks the claim
issued. Session entropy remains 256 bits; only its digest is stored. The raw token
is returned once to the authenticated internal caller with `Cache-Control:
no-store`. Absolute session lifetime is unchanged. No Gemini budgets, attempts or
concurrency reservations are consumed by verification.

Failures create no session. Invalid proofs are sanitized 403; exhausted limits
return 429; provider/network/storage failures return sanitized 503 or 504. There
are no automatic verification retries. Claims remain consumed after failures,
success, cancellation and restarts. Database finalization failure requires a
fresh proof; a lost successful response does not refund issuance or allow token
recovery. Raw provider responses, proofs and secrets are never put in logs,
URLs, public errors or response headers. External gateway/APM logging must also
be configured to avoid sensitive headers and bodies.

The service normally marks unsuccessful pending claims failed. If that update
cannot commit, a fixed storage-category warning is logged and the claim remains
pending, retaining its durable capacity and replay protection. Crashed or stuck
workers are not cleared automatically. After disabling paid operations and
independently stopping **all** workers, the authorized operator may run:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 fail-pending-verifications --confirm-workers-stopped
```

This marks pending claims failed, never deletes them or refunds attempt windows,
and leaves paid shutdown enabled. The flag is an operator assertion, not proof
that workers stopped. A failure remains unresolved until checked. No public admin
endpoint is provided.

Claims are retained indefinitely in this phase. No pruning, proof reuse, automatic
repair or counter reset is implemented. Plan reviewed privacy/retention controls
before sustained deployment; existing bounded full validation can eventually deny
operations on excessive history. Provider deadlines do not bound stalled filesystem
I/O, nor recall requests already accepted upstream. Async transport cancellation
assumes the supported client cooperates; arbitrary injected code cannot be forcibly
terminated. Persistent single-instance/local-worker storage assumptions remain.

The implemented Next.js gateways privately submit proofs using scoped server
credentials, validate same-origin/CSRF boundaries, and set a secure HttpOnly
session cookie without exposing tokens to browser JavaScript. Chat uses the
session/IP-protected internal route with no legacy fallback. The local composition
passed a controlled live test before the production integration. Provider/browser
metadata collection, legal basis, notice, accessibility and retention merit
appropriate operator review; this project makes no GDPR compliance claim.

### Historical implementation milestone: session chat service

`src/session_chat.py` provides the shared in-process worker used by the
authenticated `POST /internal/session-chat` ASGI adapter and isolated local
runner. Production composition supplies the delegated identity resolver. The
production path returned a real answer; it still fails closed when authentication,
assertion binding, trusted identity, session/IP/global admission, usage limits, or
either emergency control rejects a request. A gateway signature alone is not
independent visitor-IP proof.

`SESSION_CHAT_ENABLED` defaults to `false`. Only the exact string `true` permits
internal execution; invalid spellings fail configuration validation. Enabled
configuration additionally requires existing staging authentication and enabled
session/IP admission configuration. This does not change or enable
`BOT_VERIFICATION_ENABLED`, `SESSION_ISSUANCE_ENABLED`, `SESSION_ADMISSION_ENABLED`,
`IP_ADMISSION_ENABLED`, the frontend `CHAT_ENABLED` flag or any environment file.

`SessionChatService` remains a reusable in-process service; the production ASGI
adapter supplies authenticated context and authorized identity before calling
it. `TrustedIP` is never constructed directly from browser data. See the current
pipeline documentation for the production resolver composition.

The service requires a POST-shaped scope, exactly one existing gateway bearer
and canonical `X-Portfolio-Session` token, JSON content type, no query string or
browser Origin, and absent/identity content encoding. Unknown, expired, revoked
or unverified sessions fail closed. Missing identities, raw IP strings, identity
dictionaries and all forwarded-header claims fail closed without a fallback.
Body validation reuses the strict existing `ChatRequest` (only `message`, at most
1000 characters, nonblank). Duplicate JSON fields and malformed UTF-8/JSON are
rejected without echoing content. Existing streamed body limits and the overall
chat deadline also bound upload and worker-pool admission.

The internal service invokes the existing `ChatProtectionMiddleware` supervisor
with a private `/chat` selector solely to reuse body/rate/deadline/capacity logic.
It does **not** call the application router, issue an HTTP request to `/chat`, or
fall back to legacy admission. It supplies a private worker callback that always
enters `admitted_identity`. Caller state is discarded so leases and diagnostics
cannot be supplied through the input scope. The same `ChatControls` must be used
to share process-local capacity with legacy requests.

The shared synchronous `_chat_worker` is the former `/chat` pipeline with its
admission context supplied by the caller. Legacy `/chat` still supplies its
original global admission. Session chat supplies the identity-aware adapter:
verified-session checks and rolling limits, trusted-IP limits, global day/month
budgets, durable concurrency and emergency controls are checked and reserved in
one SQLite transaction before any query embedding or generation. Provider work
runs outside database transactions. At this service's original milestone, the
ledger was schema 5 and this service introduced no schema change or migration.
The current production composition uses schema 6 for durable assertion replay;
see the current production integration and replay documentation.

Routing, hybrid retrieval, portfolio context, generation model/configuration,
transport timeouts, finish-reason validation and provider-attempt guards are
shared. Success remains `{"answer":"..."}`. Internal results contain a status,
sanitized JSON body and headers including `Cache-Control: no-store`. A 64 KiB
serialized response cap protects this new internal interface. Tokens, credentials
and visitor messages are not logged or passed to generation as authentication
metadata. The service never returns session tokens.

The existing asynchronous supervisor returns sanitized 504 on deadline expiry
without waiting for synchronous provider work. Durable and process-local slots
remain held until the actual worker and operation exit. Cancellation similarly
stops subsequent phases and retains slots during remaining work. Admissions and
provider-attempt counters are never refunded. Global emergency disable still
blocks subsequent provider attempts; session expiration/revocation after an
already-committed admission retains the previously documented no-refund semantics.

Offline tests use temporary ledgers, explicit synthetic trusted objects, mocked
Gemini responses and in-process streams. They establish internal service behavior,
not hosting-provider guarantees. Production path evidence is recorded separately;
re-review identity extraction and proxy assumptions after gateway, domain, proxy,
or trusted identity changes. See `docs/production-trust-boundary.md`.

### Historical implementation milestone: capability authentication

`CAPABILITY_AUTH_ENABLED` defaults to `false`; only the exact string `true`
enables scoped authorization. This section records its original implementation
phase. The current production deployment uses the scoped credentials and signed
assertion path documented above; runtime configuration remains operator-managed.

With the mode **off**, existing credential compatibility remains; legacy execution
now also requires the explicit policy described below. When staging
authentication is enabled, the staging bearer still protects legacy HTTP routes
and the existing verified-issuance/internal session workflows. This compatibility
mode is not credential isolation and must not be mistaken for production readiness.
Scoped credentials do not authenticate these old workflows while the mode is off.

With the mode **on**, `src/auth.py` enforces this immutable exact method/path
policy, without wildcard routes, credential fallback or caller-selected scopes:

| Method/path | Required capability / credential |
| --- | --- |
| `POST /internal/verified-sessions` | `verified_session_issuance` / `VERIFIED_SESSION_AUTH_TOKEN` |
| `POST /internal/session-chat` | `session_chat` / `SESSION_CHAT_AUTH_TOKEN`; disabled reserved-path HTTP adapter |
| `POST /chat` | `legacy_staging` / existing `STAGING_AUTH_TOKEN` |
| `POST /internal/sessions` | `legacy_staging` / existing `STAGING_AUTH_TOKEN` |
| `GET /docs`, `/redoc`, `/openapi.json` | `legacy_staging`, only if those routes are registered |
| Existing GET/HEAD health/readiness paths | Existing authentication exemption and routing behavior preserved |
| Any other HTTP method/path | Denied, including HTTP administration |

Administrative authority remains the local CLI and operating-system/storage
permissions. There is no HTTP administrator capability. Capability mode does not authorize legacy execution by itself. The separate
production deployment policy now denies it; authenticated staging requires an
explicit legacy opt-in, as documented below. Do not expose a legacy credential through a
production gateway or assume CORS/network obscurity prevents legacy access.

New server-only settings:

| Setting | Default | Requirement |
| --- | --- | --- |
| `CAPABILITY_AUTH_ENABLED` | `false` | Exact `true`/`false`; enabled mode requires valid enabled staging authentication and both scoped credentials |
| `VERIFIED_SESSION_AUTH_TOKEN` | unset | Independent 43–256 character URL-safe bearer credential |
| `SESSION_CHAT_AUTH_TOKEN` | unset | Independent 43–256 character URL-safe bearer credential |
| `VERIFIED_SESSION_CREDENTIAL_ID` | `verified-session-v1` | Non-secret operator-assigned credential identity |
| `SESSION_CHAT_CREDENTIAL_ID` | `session-chat-v1` | Non-secret operator-assigned credential identity |

Credential IDs accept 1–64 lowercase letters/digits/underscore/hyphen, starting
with a letter or digit. IDs must be distinct and cannot use reserved
`legacy-staging`. Credentials for all three capabilities must be different.
Generate secrets from at least 32 cryptographically random bytes; syntax checks
alone cannot establish entropy.
Missing required credentials, malformed values, duplicates or ambiguous IDs fail
configuration validation without echoing values. Secrets are excluded from
settings representations and must remain in server runtime secret storage, never
browser source, URLs, Git, release contexts or logs. No `.env.example` or actual
environment file needs to be read to run offline tests.

Authorization accepts exactly one bearer header with the existing strict syntax
and constant-time comparison. The route selects the expected capability and
credential, not a gateway ID or capability header. Trailing slashes, encoded path
aliases, unsupported methods, nonempty queries and unreviewed mounted path prefixes
do not inherit authorization or trigger a credential fallback. An empty query
delimiter may be indistinguishable from no query in ASGI; it never changes the
credential required for the received canonical route. Client-side normalization
that occurs before a request reaches ASGI cannot be detected here; the resulting
method/path must still satisfy the same exact capability policy.

Successful authentication mints a frozen `AuthenticatedPrincipal`: bearer
mechanism, one typed capability, non-secret credential identity, exact method/path
and server request context. It retains a credential fingerprint and private
request marker, not the raw credential. It is not accepted from HTTP JSON or
headers, not serialized into visitor responses, and not a signed identity claim.
Supplying an issuance/legacy principal to session chat, changing request context,
changing credentials, or constructing a lookalike object does not grant authority.
Request-bound principals are a trusted-code interface, not protection against
arbitrary malicious Python running inside the backend process.

Verified issuance revalidates the issuance principal inside its service before
claiming proofs or contacting the mocked/provisional provider. New-mode durable
proof bindings use credential identity/capability/fingerprint; preexisting proof
rows are not reset. The unique proof digest still prevents reuse across mode or
credential changes. No schema migration is required.

Internal `SessionChatService` requires the chat credential/capability when the
mode is on. Its private supervisor carries the original authenticated request
context rather than authorizing its internal `/chat` selector as a legacy route.
No staging Authorization header is synthesized. The admission adapters recheck
chat authorization before their existing session/IP/global reservation. TrustedIP,
verified-session checks, request validation, deadlines, worker leases, durable
quotas, emergency shutdown and provider-attempt guards remain required. A scoped
chat credential alone does not establish visitor identity or make HTTP exposure
safe.

Authentication failures are generic `Unauthorized.` responses (normally 401;
unusable injected configuration fails closed with 503), with no expected-token
details. Existing feature gates can still return 404 before authorization. Health
checks remain available. Unsupported methods in scoped mode are denied by policy,
not granted a capability merely to reach a later 405. Shared authenticated request
budgets and existing sanitized operational logging remain in force.

Rotation is operator-controlled configuration replacement and coordinated process
restart/redeployment. Use a new credential ID for each scoped credential version;
old credentials and principals are rejected by the new configuration. There is
no implicit previous-key overlap, token discovery header, public rotation endpoint
or automatic failback to compatibility mode. Existing processes retain their old
configuration until stopped. Emergency revocation therefore requires disabling
paid operations and stopping/replacing all relevant workers; already-authorized
provider work cannot be recalled. Deleting proof/admission rows is not rotation.
Rolling back code/configuration must not silently disable capability mode on an
exposed service or reset ledger history.

Before future HTTP session chat: separately implement and verify signed identity
transport and hosting-specific IP provenance, isolate or disable production legacy
chat, and update the Next.js server-only credential mapping. No frontend change,
identity assertion, production activation or new HTTP route is part of this phase.

## Production Docker package

The multi-stage Dockerfile pins Python `3.11.18-slim-bookworm` and uv `0.10.2`
by immutable multi-platform registry digests. The dependency stage uses the
committed `uv.lock` with `uv sync --frozen --no-dev --no-install-project
--no-editable --no-build`; only locked runtime dependencies are installed,
without source builds or managed Python downloads. uv and its cache remain in
the builder, not the runtime image. BuildKit and registry/package access are
needed for a first build. No host dependency installation is required.

The final image contains `/app/.venv`, allowlisted runtime/operator Python modules,
`pyproject.toml`, `uv.lock`, `release.sha256`, `data/portfolio.md`, and the
validated `data/index/portfolio.json`. Ingestion, evaluators, tests, local
configuration, and credentials are not packaged. It runs as UID/GID `10001`,
with one Uvicorn worker, no reload, host `0.0.0.0`, and `${PORT:-8080}`.
An exec startup command forwards termination signals to Uvicorn. The image's
health check calls `/ready` using the standard library without contacting Gemini.

### Prepare the existing index as a release artifact

Docker does not obtain Git-ignored files from GitHub. Before preparing a release,
supply the existing reviewed index at `data/index/portfolio.json`, together with
the matching knowledge source. For this release it contains 18 validated chunks.
Do not force-add the artifact to Git or regenerate it during builds/startup.

From the repository root, prepare a new context outside the checkout:

```sh
release_parent="$(mktemp -d)"
release_context="$release_parent/context"
.venv/bin/python -B scripts/prepare_docker_context.py "$release_context"
docker build --tag ai-portfolio-assistant:phase4b "$release_context"
```

The helper validates the existing index without importing Gemini clients,
snapshots only explicitly named files, rejects symlinked inputs and existing
destinations, and writes deterministic SHA-256 checksums for runtime inputs.
It never copies the whole data directory. Source and index bytes are preserved.
The Dockerfile verifies those checksums and runs the existing index validator
in a build step with networking disabled. Missing, corrupt, stale, or mismatched
artifacts fail preparation/build, and startup retains its own validation.

Use the helper-generated context, not `docker build .`: the checksum manifest
is generated only in that context. `.dockerignore` additionally denies every
file except the exact build/runtime allowlist, independently of `.gitignore`.
This excludes `.env*` (including `.env.example`), `.codex`, Git history, virtual
environments, credentials, tests, caches, logs, and temporary files. Review any
future additions to both the context allowlist and Dockerfile. Transfer release
artifacts through controlled CI/private artifact storage; checksums establish
consistency, not authenticity. Build/deployment access must be restricted.

The root-owned packaged source/index files have mode `0444`; their parent
directories are not writable by the application user. No runtime ingestion or
writable persistent disk is required. Release a matching knowledge/index pair
and retain the previous release for rollback. Do not bind-mount a writable
replacement over the packaged index in production.

### Run locally or supply deployment configuration

Supply `GOOGLE_API_KEY` at runtime through the platform's secret mechanism.
For the following command, securely export it in the invoking shell first;
`--env GOOGLE_API_KEY` passes it without placing its value in the command text.
Do not use Docker build arguments, image ENV declarations, or source files for
credentials. Users with Docker daemon access can inspect runtime environment
values, so restrict that access too.

```sh
local_container="$(docker run --detach --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --publish 127.0.0.1::8080 \
  --env GOOGLE_API_KEY \
  --env FRONTEND_ORIGINS=http://localhost:3000 \
  ai-portfolio-assistant:phase4b)"
docker port "$local_container" 8080/tcp
```

The ephemeral host port avoids occupied host ports and existing containers. After startup,
use the address printed by `docker port` with `curl --fail --max-time 5` for
`/health` and `/ready`; expected results are HTTP 200 with the existing health
body and `{"status":"ready"}` respectively. Only these endpoints are needed
for packaging checks. `/chat` makes live provider calls and requires separate
authorization. Stop/remove only this container when finished:

```sh
docker stop --time 10 "$local_container"
docker rm "$local_container"
```

`PORT` defaults to 8080; set it to the platform's supplied value and match the
container target port when publishing locally. `RAG_INDEX_PATH` defaults in the
image to `/app/data/index/portfolio.json`; relative overrides still resolve
against `/app`. Set `FRONTEND_ORIGINS` to the exact HTTPS production frontend
origin(s). All token/thinking, Gemini transport, deadline, body-size, rate, and
concurrency settings retain the defaults in the configuration table above.
Networking defaults to `auto`; choose `ipv4` only for an affected direct network.
No real `.env` is copied, changed, or required inside the image.

### Guaranteed offline container smoke test

Once a Docker daemon is available, the following uses a fake key and disables
all container networking. It invokes no chat requests, cannot reach Gemini,
and leaves existing containers and services alone:

```sh
smoke_container="$(docker run --detach --network none --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --env GOOGLE_API_KEY=offline-container-test-key \
  ai-portfolio-assistant:phase4b)"
```

Run health/readiness checks inside that isolated container (startup is allowed
up to 20 seconds), verify its user and artifact, then remove only that container:

```sh
docker exec -i "$smoke_container" python -B - <<'PY'
import http.client
import json
import os
from pathlib import Path
import time
from src.index_store import load_index

assert os.getuid() == 10001
index_path = Path(os.environ['RAG_INDEX_PATH'])
index = load_index(index_path)
assert not os.access(index_path, os.W_OK)
assert not os.access(index_path.parent, os.W_OK)
for excluded in ('.env', '.git', '.codex', 'tests', 'scripts', 'src/ingest.py'):
    assert not Path('/app', excluded).exists()
assert not Path('/usr/local/bin/uv').exists()
for endpoint in ('/health', '/ready'):
    deadline = time.monotonic() + 20
    while True:
        connection = http.client.HTTPConnection('127.0.0.1', int(os.environ['PORT']), timeout=2)
        try:
            connection.request('GET', endpoint)
            response = connection.getresponse()
            body = json.loads(response.read())
            assert response.status == 200
            if endpoint == '/ready':
                assert body == {'status': 'ready'}
            print(endpoint, response.status, body)
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
        finally:
            connection.close()
print('Validated non-root, read-only container index:', len(index.chunks), 'chunks')
PY
docker stop --time 10 "$smoke_container"
docker rm "$smoke_container"
```

The host offline suite also covers release allowlisting, symlink rejection,
matching source/index bytes, checksums, and failure cleanup:

```sh
.venv/bin/python -B -m unittest discover -s tests -v
git diff --check
```

Actual image/container checks require a running Docker daemon. A Docker CLI
without its daemon cannot build or run this package; start Docker separately
and rerun the commands above. Do not infer image success from unit tests alone.
Those package checks describe the original release-preparation milestone. The
production image and successful request are recorded in the current production
status above. Durable SQLite budgets are shared by the configured single
instance; the additional peer limiter and worker capacity remain process-local.
Blocked synchronous workers can outlive an HTTP timeout until they exit. Update
pinned image digests deliberately for security releases. Reproducibility means
pinned build inputs and dependencies, not identical image bytes across
architectures.

---

## Frontend Integration

The Next.js portfolio uses same-origin `POST /api/chat/session` for a genuine
Turnstile proof, then `POST /api/chat` for a message. The trusted server gateway
calls FastAPI `POST /internal/verified-sessions` and
`POST /internal/session-chat`. Backend session tokens stay in the Secure,
HttpOnly, SameSite=Strict `__Host-portfolio-chat` cookie; gateway credentials and
Gemini keys never enter browser JavaScript.

For the verified local setup, use **https://localhost:3443**. The HTTPS launcher
reuses the gateway factories, connects only to `127.0.0.1:8001`, and derives the
explicit development identity from its loopback socket. Do not configure a
browser-visible backend URL or use legacy `/chat`. The retired public API-URL
variable is not used by this flow. Production uses the separately composed
Vercel delegated identity path documented in `docs/production-integration.md`.

---

## Historical implementation checklist

This checklist records the state after the initial local integration milestone.
It is not the current deployment status; see the production status at the top of
this README and `docs/production-integration.md`.

Completed:

- portfolio knowledge base
- document chunking
- Gemini embeddings
- semantic retrieval
- BM25 lexical retrieval
- hybrid ranking
- deterministic query expansion
- project collection query routing
- grounded Gemini response generation
- FastAPI API
- input validation
- configurable CORS
- retrieval evaluation
- query-router evaluation
- Next.js portfolio integration
- conversational frontend interface

The initial deployment checklist was later completed. The production response
reported on 2026-12-10 is separately recorded above.

---

## Related Project

The frontend portfolio is maintained separately:

**AI Engineer Portfolio Website**  
https://github.com/timoajayi/ai-engineer-portfolio

---

## Author

**Timothy Ajayi**

AI Engineer focused on machine learning, LLM applications, RAG, agentic AI, backend systems, and MLOps.

### Durable gateway assertion replay protection (internal only)

Schema 6 adds permanent, atomic consume-once gateway assertion claims, separate
from version 5 bot-proof claims. Only an intact result from the replay service's
configured verifier instance is eligible. Re-signing the same issuer/audience/
key-ID/nonce does not reset consumption. The SQLite transaction commits before
any future downstream admission or execution; errors and lost responses do not
refund claims. This does not enable a route, create TrustedIP, or authorize paid
work. Existing scoped authentication, session/IP/global admission, emergency
shutdown and provider guards remain separate requirements.

The explicit local operator command is `migrate-v6` with
`--confirm-workers-stopped`, after disabling paid usage, independently confirming
all workers stopped, validating host time and taking a consistent private backup.
No constructor or HTTP request migrates storage; ordinary startup does not migrate
either. Initialization remains version 1; existing operations support their
previous versions and validated version 6. The only startup migration exception is
the narrowly gated, backup-preserving interrupted-bootstrap recovery documented
above. There is no automatic repair, refund or replay cleanup.

See [gateway replay and version 6 migration](docs/gateway-replay-v6.md) for the
schema, exact digest, prerequisites, failure/rollback procedure, clock assumptions,
permanent retention, storage limits and its use in the current HTTP pipeline. See also
[assertion protocol](docs/gateway-assertions-v1.md). A synchronized trusted clock,
persistent local storage and one coordinated ledger remain deployment requirements.
Replay protection is a required gate in the authenticated production pipeline;
this earlier component phase did not change activation settings.

### Historical implementation milestone: authenticated internal session-chat pipeline

`src/authenticated_session_chat.py` composes existing scoped session-chat bearer
authentication, exact signed request binding, durable schema 6 replay consumption,
an explicitly injected trusted identity resolver and `SessionChatService`.
An immutable server-controlled authority mapping binds credential identity to
issuer, audience, signing key IDs, capability and ingress policy. No request
header chooses this mapping. The outer ASGI adapter and production composition
are now documented in the current HTTP and production integration references.

Replay is consumed before resolver/session admission; downstream rejection,
timeout, cancellation and lost responses do not refund it. The existing atomic
session/IP/global limits and provider guards remain authoritative. One monotonic
deadline includes preprocessing, replay and resolver work and is inherited by the
existing worker; blocked synchronous work keeps its capacity until actual exit.

There is no default identity resolver. The Render production composition supplies
the approved Vercel delegation; offline tests use separate synthetic fixture
evidence. The successful production request confirms that configured path for
one transaction, not arbitrary future proxy configurations.

See [internal pipeline contract](docs/authenticated-session-chat.md) for interfaces,
resolver obligations, deadline propagation, failure ordering and offline tests.
See `docs/production-integration.md` for current deployment status.

### Internal HTTP session-chat adapter

`POST /internal/session-chat` uses an outer ASGI adapter that delegates to the
existing authenticated pipeline. No FastAPI/OpenAPI route is registered. It
remains disabled by default through `SESSION_CHAT_HTTP_ENABLED=false`; only exact
`true` passes configuration, and existing scoped/session/IP feature requirements
remain mandatory. Enabling the flag without a matching server-composed pipeline
and independently trusted resolver fails startup. There is no environment-selectable
fixture resolver, key loader or trusted-header fallback.

The contract requires one Authorization bearer, canonical `X-Portfolio-Session`,
`X-Portfolio-Gateway-Assertion` and exact `Content-Type: application/json`. It
rejects browser origins, forwarded identity headers, ambiguous framing, aliases,
queries, compression and malformed JSON/Unicode. Message validation reuses
ChatRequest, preserving its 1,000-codepoint limit. Body bytes are bounded while
reading and verified unchanged; upload is bounded to five seconds and the
remaining overall deadline. The same monotonic deadline covers upload through
response preparation, with existing worker-owned cleanup and no replay refunds.

See [HTTP adapter contract](docs/session-chat-http.md) for limits, failure behavior,
and offline tests. The production request path has returned a real answer; offline
fixtures do not independently establish hosting-provider guarantees. Legacy
`/chat` retains authenticated staging behavior and is denied by production policy;
the secure route has no legacy fallback.

### Historical implementation milestone: production identity boundary and legacy execution policy

The default `BACKEND_DEPLOYMENT_POLICY=production` and `LEGACY_CHAT_ENABLED=false`
deny legacy `/chat` before admission or provider execution. Production policy
rejects any enabled legacy flag. Deliberate isolated staging requires exact
`staging` policy, explicit legacy opt-in and valid enabled staging authentication.
Legacy and secure HTTP chat cannot be enabled together. Anonymous local legacy
execution and `/chat/` redirect compatibility are intentionally removed. Scoped
credentials never fall back to the legacy credential. Real environment files
were not changed.

The original review treated Vercel/Railway as provisional and had no production
identity composition. The deployed architecture is now Vercel/Render, and the
delegated resolver and authenticated HTTP adapter are present. A real production
answer was observed on 2026-12-10; see the current [trust-boundary review](docs/production-trust-boundary.md)
and [production integration record](docs/production-integration.md). Earlier
release-context checks remain historical evidence, not a current vulnerability
assessment.

### Isolated local assistant runner

See [secure local development](docs/local-development.md) for the loopback HTTPS
launcher and dedicated FastAPI composition. They reuse the existing gateway,
assertion/replay, verified-session, admission and RAG code without changing
production defaults or frontend source. Init creates separate private development
state with both emergency switches disabled. Live provider use requires separate
explicit authorization. Mocked cross-language integration and a controlled local
live-provider question were verified during development. A separate real
production answer was observed on 2026-12-10; see `docs/production-integration.md`.
