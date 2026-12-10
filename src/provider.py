"""Provider transport policy and deliberately sanitized error classification."""

import json
import logging

import httpx
from google.genai import errors, types
from src.diagnostics import ChatDeadlineExceeded
from src.config import validate_network_policy
from src.usage import UsageDenied


ERROR_DETAIL = "The AI assistant could not generate a response."
GENERATION_MODEL = "gemini-3.8-flash"

_SDK_ERROR_STATUSES = frozenset({
    'CANCELLED', 'UNKNOWN', 'INVALID_ARGUMENT', 'DEADLINE_EXCEEDED', 'NOT_FOUND',
    'ALREADY_EXISTS', 'PERMISSION_DENIED', 'UNAUTHENTICATED', 'RESOURCE_EXHAUSTED',
    'FAILED_PRECONDITION', 'ABORTED', 'OUT_OF_RANGE', 'UNIMPLEMENTED', 'INTERNAL',
    'UNAVAILABLE', 'DATA_LOSS',
})
_PROVIDER_ERROR_TYPES = (
    errors.APIError, errors.ClientError, errors.ServerError,
    httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.ConnectTimeout,
    httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout,
    httpx.RemoteProtocolError, httpx.LocalProtocolError, httpx.DecodingError,
    TimeoutError, ValueError, RuntimeError,
)
_REJECTION_REASONS = frozenset({
    'API_KEY_INVALID', 'API_KEY_EXPIRED', 'API_KEY_SERVICE_BLOCKED',
    'API_KEY_HTTP_REFERRER_BLOCKED', 'API_KEY_IP_ADDRESS_BLOCKED',
    'SERVICE_DISABLED', 'BILLING_DISABLED', 'CONSUMER_INVALID',
    'ACCESS_TOKEN_SCOPE_INSUFFICIENT', 'MODEL_NOT_FOUND', 'MODEL_ACCESS_DENIED',
    'QUOTA_EXCEEDED',
})


def _structured_rejection_reason(error):
    """Extract only a narrowly allowlisted Google ErrorInfo reason."""
    if not isinstance(error, errors.APIError) or type(error.details) is not dict:
        return None
    envelope = error.details.get('error', error.details)
    if type(envelope) is not dict:
        return None
    details = envelope.get('details', [])
    if type(details) is not list or len(details) > 16:
        return None
    reasons = set()
    for item in details:
        if type(item) is not dict or item.get('@type') != 'type.googleapis.com/google.rpc.ErrorInfo':
            continue
        reason, domain = item.get('reason'), item.get('domain')
        if (type(domain) is not str or domain not in ('googleapis.com', 'generativelanguage.googleapis.com')
                or type(reason) is not str or reason not in _REJECTION_REASONS):
            return None
        reasons.add(reason)
    return next(iter(reasons)) if len(reasons) == 1 else None


def log_provider_failure(error, *, operation, client, model, generation_config=None):
    """Emit bounded metadata only; logging must never replace provider handling."""
    try:
        code = error.code if isinstance(error, errors.APIError) else None
        status = error.status if isinstance(error, errors.APIError) else None
        mode = getattr(client, 'vertexai', None)
        record = {
            'upstream_http_status': code if type(code) is int and 100 <= code <= 599 else None,
            'sdk_status': status if type(status) is str and status in _SDK_ERROR_STATUSES else None,
            'exception_class': next((kind.__name__ for kind in _PROVIDER_ERROR_TYPES
                                     if type(error) is kind), 'Exception'),
            'operation': operation if operation in ('embedding', 'generation') else 'unknown',
            'api_mode': 'developer' if mode is False else 'vertex' if mode is True else 'unknown',
            'rejection_reason': _structured_rejection_reason(error),
        }
        if operation == 'generation':
            record['model'] = model if model == GENERATION_MODEL else 'unknown'
            config = generation_config if type(generation_config) is dict else {}
            level = config.get('thinking_level')
            output = config.get('max_output_tokens')
            record['generation_config'] = {
                'max_output_tokens': output if type(output) is int and 1 <= output <= 65536 else None,
                'thinking_level': level if level in ('LOW', 'MEDIUM', 'HIGH') else None,
                'automatic_continuation': (config.get('automatic_continuation')
                                           if type(config.get('automatic_continuation')) is bool else None),
                'temperature': None,  # The application intentionally leaves temperature unset.
            }
        logging.getLogger('portfolio.api').warning(json.dumps(record))
    except Exception:
        pass  # A diagnostic sink failure must not replace the provider failure.


def http_options(timeout_ms: int, *, network_policy: str = "auto") -> types.HttpOptions:
    # In google-genai 2.30.1 timeout is milliseconds; attempts includes the
    # original request. One attempt means zero automatic retries.
    policy = validate_network_policy(network_policy)
    client_args = None
    if policy == "ipv4":
        # Public SDK passthrough + public HTTPX IPv4 source binding. The
        # destination remains the SDK's hostname, preserving DNS, TLS/SNI,
        # and hostname validation. SDK-owned HTTPX clients close this transport.
        client_args = {"transport": httpx.HTTPTransport(
            local_address="0.0.0.0", verify=True, retries=0, trust_env=True
        )}
    return types.HttpOptions(
        timeout=timeout_ms,
        retry_options=types.HttpRetryOptions(attempts=1),
        client_args=client_args,
    )


class EmptyResponseError(Exception):
    pass


class BlockedResponseError(Exception):
    pass


class IncompleteResponseError(Exception):
    pass


class InvalidResponseError(Exception):
    pass


FINISH_REASONS = frozenset(reason.value for reason in types.FinishReason)
BLOCKED_REASONS = frozenset({
    "SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION",
    "IMAGE_SAFETY", "IMAGE_PROHIBITED_CONTENT", "IMAGE_RECITATION",
})
TOKEN_FIELDS = (
    "prompt_token_count", "candidates_token_count", "thoughts_token_count",
    "total_token_count",
)


def response_candidates(response):
    candidates = getattr(response, "candidates", None)
    return candidates if isinstance(candidates, (list, tuple)) else ()


def finish_reason(candidate) -> str:
    reason = getattr(candidate, "finish_reason", None)
    if reason is None:
        return "MISSING"
    if isinstance(reason, types.FinishReason):
        reason = reason.value
    if type(reason) is not str:
        return "MALFORMED"
    # Never copy an arbitrary upstream string into logs.
    return reason if reason in FINISH_REASONS else "UNKNOWN"


def generation_metadata(response) -> dict:
    candidates = response_candidates(response)
    metadata = {
        "finish_reason": finish_reason(candidates[0]) if candidates else "MISSING_CANDIDATE",
    }
    usage = getattr(response, "usage_metadata", None)
    for name in TOKEN_FIELDS:
        value = getattr(usage, name, None)
        # Reject booleans, strings, negative/nonfinite and unreasonable values.
        metadata[name] = value if type(value) is int and 0 <= value <= 2**63 - 1 else None
    return metadata


def response_text(response) -> str:
    feedback = getattr(response, "prompt_feedback", None)
    reason = getattr(feedback, "block_reason", None)
    reason = getattr(reason, "value", reason)
    if reason not in (None, 0, "BLOCK_REASON_UNSPECIFIED"):
        raise BlockedResponseError()
    candidates = response_candidates(response)
    if not candidates:
        raise InvalidResponseError()
    reasons = [finish_reason(candidate) for candidate in candidates]
    if any(reason in BLOCKED_REASONS for reason in reasons):
        raise BlockedResponseError()
    if any(reason in ("MAX_TOKENS", "CONTINUATION") for reason in reasons):
        raise IncompleteResponseError()
    if any(reason != "STOP" for reason in reasons):
        raise InvalidResponseError()
    answer = getattr(response, "text", None)
    if not isinstance(answer, str) or not answer.strip():
        raise EmptyResponseError()
    return answer


def classify_failure(error: Exception) -> tuple[int, str, dict[str, str]]:
    if isinstance(error, UsageDenied):
        return error.status, error.category, {}
    if isinstance(error, ChatDeadlineExceeded):
        return 504, "deadline", {}
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return 504, "timeout", {}
    if isinstance(error, BlockedResponseError):
        return 502, "blocked_response", {}
    if isinstance(error, EmptyResponseError):
        return 502, "empty_response", {}
    if isinstance(error, IncompleteResponseError):
        return 502, "incomplete_response", {}
    if isinstance(error, InvalidResponseError):
        return 502, "invalid_response", {}
    if isinstance(error, errors.APIError):
        if error.code in (408, 504):
            return 504, "timeout", {}
        if error.code == 429:
            return 503, "quota", {"Retry-After": "60"}
        return 502, "provider_error", {}
    if isinstance(error, httpx.RequestError):
        return 502, "provider_connection", {}
    return 500, "unexpected", {}
