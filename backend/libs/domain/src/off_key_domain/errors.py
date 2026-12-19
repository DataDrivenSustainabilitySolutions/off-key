"""Domain-level errors for data-service use cases."""

from typing import Literal


class DomainError(Exception):
    """Base class for domain/application errors."""


class NotFoundError(DomainError):
    """Raised when a requested resource does not exist."""


class ConflictError(DomainError):
    """Raised for conflicts, e.g. duplicate resources."""


class AuthenticationError(DomainError):
    """Raised for authentication/authorization failures."""


class ForbiddenError(DomainError):
    """Raised when the caller is known but may not do this."""


class ValidationError(DomainError):
    """Raised for invalid input or domain invariants."""


class InfrastructureError(DomainError):
    """Raised for infrastructure failures (DB/network/system)."""


class UnavailableError(DomainError):
    """Raised when this server is not set up for what was asked."""


class BackpressureError(DomainError):
    """Raised when ingestion capacity is saturated or the database is unavailable."""

    def __init__(
        self,
        message: str,
        *,
        reason: Literal["busy", "maintenance", "database"],
        retry_after: int = 5,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.retry_after = retry_after


class PayloadTooLargeError(DomainError):
    """Raised when an incoming batch exceeds configured byte or sample limits."""
