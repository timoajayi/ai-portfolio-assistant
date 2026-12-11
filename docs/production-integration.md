# Production integration: Vercel gateway to Render FastAPI

## Verified status

On 2026-12-10, the deployed portfolio assistant returned a real answer to a
portfolio question through the production website. The operator also verified
persistent usage accounting and both SQLite emergency controls. The verified
backend source commit is `0fafcd782d6dc6d1c1b78018e488f3ee34ff9833`; the
corresponding immutable image is
`ghcr.io/timoajayi/ai-portfolio-assistant@sha256:0b3836412c6e9817a53488bd8e2f7661049d817c1bbe2960dd2bec3cabc4dff3`.

This is evidence that one end-to-end production request completed. It is not a
load test or a guarantee of future provider availability. No secret values or
production environment dumps belong in this document. The actual current Vercel
operator-gate setting is separate from this backend verification and must be
checked in Vercel when determining whether access is open to all visitors.

## Request architecture

```text
Browser
  -> Vercel POST /api/chat/session
  -> scoped session-issuance credential and server-side Cloudflare Siteverify
  -> verified session token in Secure, HttpOnly, SameSite=Strict cookie
  -> Vercel POST /api/chat
  -> operator/access gate, browser request validation, scoped chat credential
  -> signed assertion binding method, path, exact body bytes, session, identity,
     gateway authority, signing key, and ingress policy
  -> Render POST /internal/session-chat
  -> scoped authentication and assertion verification
  -> durable SQLite replay claim
  -> production trusted-identity resolver
  -> verified-session, session/IP/global budget, concurrency and emergency gates
  -> existing RAG retrieval and bounded Gemini embedding/generation
  -> sanitized {"answer":"..."} response
```

The production flow reuses `SessionChatService` and the existing shared RAG and
provider worker. It does not dispatch through legacy `POST /chat`. The adapter is
implemented as ASGI middleware around FastAPI, so it does not appear as a normal
FastAPI/OpenAPI route. Backend production composition is in
`src/production_chat.py`; the HTTP contract and failure behavior are documented
in [session-chat-http.md](session-chat-http.md).

## Authentication and visitor identity

`src/production_chat.py` composes the existing capability authenticator,
gateway-assertion verifier, schema-6 replay service, trusted identity resolver,
and session-chat service. The server-controlled authority mapping binds the
credential identity, issuer, audience, allowed signing keys, capability, and
`vercel-direct-v1` ingress policy. Assertions bind the canonical visitor identity
to the exact request and session. A signature by itself is not visitor-IP proof.

The Render runtime peer is the gateway/proxy, not the browser. The production
resolver applies the approved Vercel delegation and handles the known Render
forwarding-header behavior without treating arbitrary browser-supplied identity
headers as authority. It fails closed on policy or identity mismatch. The
successful production request verified this configured path for that request;
it does not establish a general guarantee for changed proxy chains, alternate
domains, or future hosting configuration. Such changes require renewed ingress
review.

The frontend and backend use separate scoped credentials for session issuance
and chat. Secrets, signing keys, HMAC keys, session tokens, and Turnstile proofs
must remain in their respective server-side secret stores. The production
legacy policy keeps `POST /chat` unavailable for execution and there is no
credential fallback from the internal session-chat path.

## Feature gates and deployment defaults

Backend defaults remain fail-closed. Relevant runtime flags include
`BACKEND_DEPLOYMENT_POLICY=production`, `LEGACY_CHAT_ENABLED=false`,
`CAPABILITY_AUTH_ENABLED`, `SESSION_CHAT_ENABLED`,
`SESSION_CHAT_HTTP_ENABLED`, `SESSION_ADMISSION_ENABLED`, `IP_ADMISSION_ENABLED`,
`SESSION_ISSUANCE_ENABLED`, and `BOT_VERIFICATION_ENABLED`. Their dependency and
validation rules are enforced by `Settings.from_env()` in `src/config.py`.
Frontend chat and session issuance also have separate gates; the temporary
operator-access gate is a distinct frontend control. Source defaults do not
prove current hosting values. Verify effective production configuration through
the hosting dashboards or the documented sanitized configuration report; never
print secrets.

Cloudflare Turnstile is verified server-side for session issuance. The expected
action is `portfolio_session`; permitted hostnames are an explicit backend
configuration. The verified session is stored in the existing secure cookie.
Issuance and chat remain subject to their separate feature flags and durable
emergency controls.

## RAG knowledge privacy boundary

`data/portfolio.md` is the approved source for professional portfolio facts. The
matching generated index contains chunk text and embeddings derived from that
source. It is limited to professional experience, education, technical skills,
qualifications, and project information. Private CV documents, residential
addresses, personal telephone numbers, dates of birth, and private reference
contact details are excluded from both the source and derived index. Index
validation checks source digest, chunk text/order, model, and dimensions; do not
edit the generated index independently of its source.

The assistant prompt grounds answers in retrieved portfolio context and directs
it to report unsupported information as unavailable. This is not a substitute
for keeping private material out of the retrieval source.

## Persistent usage accounting and emergency operation

The production ledger is the schema-6 SQLite database at
`/var/lib/ai-portfolio-assistant/usage.sqlite3` on Render's persistent disk. The
container runs as UID/GID `10001:10001`, with one instance and one Uvicorn worker
for the current SQLite deployment. Normal startup validates the existing ledger;
`LEDGER_BOOTSTRAP_ONCE` must be false after initial setup. Do not initialize,
migrate, reset, or replace the operational ledger as part of routine startup.

`USAGE_DAILY_LIMIT`, `USAGE_MONTHLY_LIMIT`, `USAGE_MAX_CONCURRENT`, session/IP
admission limits, issuance limits, body/message limits, provider timeouts, and
generation output limits are configured at runtime. README tables document
repository defaults and accepted ranges, not independently verified current
Render overrides. Request budgets constrain admitted operations; they are not
an exact monetary spending cap.

Read-only switch checks use the existing CLI:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 status
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 issuance-status
```

To stop new paid work and session issuance, use the existing durable controls:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 disable
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 disable-issuance
```

To restore operation after an authorized stop, clear the paid-use switch first,
then the issuance switch:

```sh
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 enable
python -B -m src.usage_admin --database /var/lib/ai-portfolio-assistant/usage.sqlite3 enable-issuance
```

These commands must be run only by an authorized operator in Render Shell. They
were not run while updating this documentation. A shutdown blocks new work; it
cannot cancel a provider request already in progress.

## Release, testing, and rollback

The production image is built from the allowlisted release context, includes the
source-matched 18-chunk index, runs non-root, and is pinned by immutable digest.
The verified baseline image reference above is the rollback target for this
release. In a rollback, first disable new paid work/issuance with the ledger
controls, then configure Render to deploy the immutable image digest. Preserve
the persistent disk and ledger; keep bootstrap disabled and do not run migrations
or resets as part of rollback. Re-enable controls only after the restored service
has been verified and an operator approves it.

Offline regression tests use disposable SQLite, synthetic credentials, mocked
Siteverify/Gemini calls, and blocked external networking. They validate
authentication, assertion/body/session binding, durable replay, identity
resolution, admission, usage accounting, emergency controls, RAG execution,
response sanitization, and failure behavior. They do not make paid provider
requests. The production answer reported above is separate live evidence and is
not recreated by test runs.

Historical phase documents retain the implementation context and test results
from when each component was introduced. Their then-current deployment status
is superseded by this document; their descriptions of protocol and failure
behavior remain applicable where not explicitly changed here.
