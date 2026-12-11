# Production trust boundary: Vercel gateway and Render backend

## Current status

The deployed Vercel-to-Render assistant returned a real portfolio answer on
2026-12-10. This confirms the configured production request path completed for
that request. The verified backend commit and immutable image are recorded in
[production integration](production-integration.md). Earlier Phase 6B-4G-3
research described Vercel/Railway as provisional and the production resolver as
absent; those statements were accurate at that earlier point and are superseded
by the current implementation and deployment described here.

A successful request is not a provider guarantee or an exhaustive proxy-spoofing
test. Continue to treat hosting/proxy changes, alternate domains, and changes to
the identity source as security-sensitive deployment changes.

## Current request path

```mermaid
flowchart TD
    B[Browser] --> V[Vercel production ingress]
    V --> N[Next.js session and chat gateways]
    N -->|Scoped bearer and exact-request HMAC assertion| R[Render HTTPS ingress]
    R --> A[FastAPI authenticated session-chat ASGI adapter]
    A --> C[Scoped principal and assertion binding]
    C --> P[Durable schema-6 replay claim]
    P --> I[Server-composed Vercel delegated identity resolver]
    I --> Q[Verified session + session/IP/global/concurrency admission]
    Q --> W[Existing RAG/Gemini worker and provider guards]
    Q --- D[Persistent SQLite usage ledger]
    R --> L[Legacy /chat: denied by production policy]
```

The internal adapter is implemented as ASGI middleware around the FastAPI
application, rather than a registered FastAPI/OpenAPI operation. It accepts only
the canonical internal path and strict request contract. The production
composition is in `src/production_chat.py`; the detailed contract is in
[session-chat-http.md](session-chat-http.md).

## Delegated visitor identity

The Render socket peer identifies the gateway/proxy, not the original browser.
The production design therefore delegates visitor identity through the
authenticated Vercel gateway. The HMAC assertion binds the canonical identity,
fixed ingress policy, signing authority, method, path, session, and exact body
bytes. Backend `GatewayAuthority` and the explicitly composed resolver verify
that context before creating `TrustedIP` and entering admission.

The fixed policy is `vercel-direct-v1`; request-derived headers do not select a
policy or resolver. Render's infrastructure-added forwarding metadata is handled
by the production adapter's narrow policy, while browser-controlled identity
headers remain rejected. A valid signature authenticates the gateway's statement
but is not independent proof of the visitor's network address. Protect the
gateway credential and signing key, keep them distinct from issuance, IP-HMAC,
legacy, and Gemini secrets, and rotate them through the configured authority/key
window if compromised.

The observed production answer confirms that the deployed gateway and backend
accepted one real request under this contract. It does not prove that every
possible request path, domain, CDN chain, or future provider behavior is safe.
Re-review identity extraction and proxy assumptions before changing hosting,
custom domains, CDN configuration, or the ingress policy.

## Legacy endpoint isolation

`BACKEND_DEPLOYMENT_POLICY=production` with `LEGACY_CHAT_ENABLED=false` denies
legacy `POST /chat` before admission or provider execution. Production policy
rejects an enabled legacy flag. Isolated legacy staging requires an explicit
staging policy, explicit opt-in, and valid staging authentication; it cannot be
combined with enabled secure HTTP session chat. The secure gateway never falls
back to `/chat`, and scoped session-chat credentials do not authorize the legacy
route. Keep the Render production policy and legacy flag under operator control.

## Durable accounting and deployment assumptions

The live deployment uses one Render instance/worker with a schema-6 SQLite ledger
on the persistent disk at `/var/lib/ai-portfolio-assistant/usage.sqlite3`.
Admission and replay state share that ledger. Do not scale to independent
per-instance ledgers or replace the persistent volume without a reviewed storage
plan. The image runs as UID/GID `10001:10001`; normal startup validates the
existing ledger and does not migrate it. Bootstrap must remain disabled after
initialization.

Global/session/IP quotas, bot-proof admission, request deadlines, provider
timeouts, output limits, and both persistent emergency controls remain in force.
Their repository defaults and validation are documented in the README; defaults
are not a substitute for checking effective Render settings. Admission budgets
limit operations, not exact Gemini charges. Readiness checks app/index readiness,
not whether the provider is available or the ledger switch is enabled.

## Historical tests and current evidence

Offline tests cover spoofed and malformed identity input, mismatched assertions,
credential/authority/key binding, replay, session/IP/global quotas, emergency
controls, cancellation, and failure sanitization with synthetic identities and
temporary databases. They do not prove hosting-provider behavior. Separately,
the operator-reported real production response on 2026-12-10 verifies one complete
Vercel-to-Render-to-RAG/Gemini transaction. No load or broad ingress fuzz test is
claimed by that observation.

For deployment status, limits, persistent storage, emergency commands, and
immutable-image rollback, use [production integration](production-integration.md)
as the current operational reference. This file's original Phase 6B-4G-3
assessment is historical; it is retained here only as an explanation of how the
delegated trust boundary evolved.
