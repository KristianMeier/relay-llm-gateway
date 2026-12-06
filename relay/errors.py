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

    `retryable` says whether trying again (on the same or another provider)
    can help: timeouts, connection errors, 408, 429, 5xx and 529 are retryable;
    other 4xx are the client's fault and are passed straight through.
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
    ):
        super().__init__(message, status_code=status_code)
        self.provider = provider
        self.retryable = retryable
        self.kind = kind  # http | timeout | connection | stream


RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def status_is_retryable(status: int) -> bool:
    return status in RETRYABLE_STATUS or status >= 500
