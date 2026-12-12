"""Errors raised inside the gateway, rendered in OpenAI's error format."""

from __future__ import annotations


class RelayError(Exception):
    """Base error. `status_code` is what the client sees."""

    status_code = 500
    error_type = "server_error"

    def __init__(self, message: str, *, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        self.code = code

    def to_dict(self) -> dict:
        return {"error": {"message": self.message, "type": self.error_type, "param": None, "code": self.code}}


class BadRequest(RelayError):
    status_code = 400
    error_type = "invalid_request_error"


class ModelNotFound(RelayError):
    status_code = 404
    error_type = "invalid_request_error"


class ProviderError(RelayError):
    """An upstream provider failed.

    retryable    trying the same provider again can help (timeouts, connection
                 errors, 408/409/425/429, 5xx, 529).
    fallback_ok  another provider may succeed: every retryable error, plus
                 provider-side problems that only its owner can fix (401/403/404
                 upstream, 402 out of credits, missing key). A 400/413/422 means the request itself is bad,
                 so it is returned to the client without fallback.
    """

    error_type = "upstream_error"

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 502,
        retryable: bool = True,
        kind: str = "http",
        upstream_status: int | None = None,
        retry_after: float | None = None,
    ):
        super().__init__(message, status_code=status_code)
        self.provider = provider
        self.retryable = retryable
        self.kind = kind  # http | timeout | connection | stream | config
        self.upstream_status = upstream_status
        self.retry_after = retry_after

    @property
    def fallback_ok(self) -> bool:
        return self.retryable or self.kind == "config" or self.upstream_status in (401, 402, 403, 404)

    @property
    def counts_against_provider(self) -> bool:
        """Whether this failure says something about the provider's health
        (and so feeds its circuit breaker)."""
        return self.fallback_ok


class AllTargetsFailed(RelayError):
    status_code = 503
    error_type = "upstream_error"


RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
CLIENT_FAULT_STATUS = {400, 413, 422}


def status_is_retryable(status: int) -> bool:
    return status in RETRYABLE_STATUS or status >= 500


def client_status_for(upstream_status: int) -> int:
    """The status the gateway's client sees for an upstream HTTP error."""
    if upstream_status in CLIENT_FAULT_STATUS or upstream_status == 429:
        return upstream_status
    return 502
