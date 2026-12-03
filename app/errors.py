class DomainError(Exception):
    """A business-rule failure that maps cleanly to an HTTP error response."""

    status_code = 400

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(DomainError):
    status_code = 404


class InsufficientFunds(DomainError):
    status_code = 422


class InvalidTransfer(DomainError):
    status_code = 422


class IdempotencyConflict(DomainError):
    """Same Idempotency-Key reused with a different request body."""

    status_code = 409
