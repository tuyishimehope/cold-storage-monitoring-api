"""Errors the services raise; app.main turns them into HTTP responses."""


class NotFoundError(Exception):
    """Something the request names does not exist (404)."""


class ConflictError(Exception):
    """The request clashes with what is stored (409)."""


class InvalidRequestError(Exception):
    """The request is well-formed but not allowed (422)."""
