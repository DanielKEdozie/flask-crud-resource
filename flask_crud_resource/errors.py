"""Structured JSON API error classes and shorthand constructors."""
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """Base HTTP JSON error raised inside API resources."""

    status_code: int = 500
    title: str = 'Internal Server Error'

    def __init__(
        self,
        message: str | None = None,
        details: Any = None,
        *,
        status_code: int | None = None,
        title: str | None = None,
    ):
        self.message = message or self.title
        if status_code is not None:
            self.status_code = status_code
        if title is not None:
            self.title = title
        self.details = details
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {'title': self.title, 'message': self.message}
        if self.details is not None:
            body['details'] = self.details
        return body


class BadRequest(ApiError):
    status_code = 400
    title = 'Bad Request'


class Unauthorized(ApiError):
    status_code = 401
    title = 'Unauthorized'


class Forbidden(ApiError):
    status_code = 403
    title = 'Forbidden'


class NotFound(ApiError):
    status_code = 404
    title = 'Not Found'


class Conflict(ApiError):
    status_code = 409
    title = 'Conflict'


class UnprocessableEntity(ApiError):
    status_code = 422
    title = 'Unprocessable Entity'


class InternalServerError(ApiError):
    status_code = 500
    title = 'Internal Server Error'


# Common aliases
BadRequestError = BadRequest
UnauthorizedError = Unauthorized
ForbiddenError = Forbidden
NotFoundError = NotFound
ConflictError = Conflict


# Functional helpers
def bad_request(message: str | None = None, *, details: Any = None) -> BadRequest:
    return BadRequest(message, details=details)


def unauthorized(message: str | None = None, *, details: Any = None) -> Unauthorized:
    return Unauthorized(message, details=details)


def forbidden(message: str | None = None, *, details: Any = None) -> Forbidden:
    return Forbidden(message, details=details)


def not_found(message: str | None = None, *, details: Any = None) -> NotFound:
    return NotFound(message, details=details)


def conflict(message: str | None = None, *, details: Any = None) -> Conflict:
    return Conflict(message, details=details)


__all__ = [
    'ApiError',
    'BadRequest',
    'Unauthorized',
    'Forbidden',
    'NotFound',
    'Conflict',
    'UnprocessableEntity',
    'InternalServerError',
    'BadRequestError',
    'UnauthorizedError',
    'ForbiddenError',
    'NotFoundError',
    'ConflictError',
    'bad_request',
    'unauthorized',
    'forbidden',
    'not_found',
    'conflict',
]
