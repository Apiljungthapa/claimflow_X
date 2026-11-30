class AppError(Exception):
    status_code: int = 400
    code: str = "APP_ERROR"
    message: str = "Application error"

    def __init__(self, message: str | None = None, *, headers: dict[str, str] | None = None, details: list | None = None):
        self.message = message or self.message
        self.headers = headers
        self.details = details
        super().__init__(self.message)


class BadRequestError(AppError):
    status_code, code, message = 400, "BAD_REQUEST", "Bad request"


class FormValidationError(AppError):
    """details = [{"field": key, "message": ...}]"""

    status_code, code, message = 422, "FORM_INVALID", "Please fix the highlighted fields"


class UnauthorizedError(AppError):
    status_code, code, message = 401, "UNAUTHORIZED", "Not authenticated"

    def __init__(self, message: str | None = None):
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class ForbiddenError(AppError):
    status_code, code, message = 403, "FORBIDDEN", "You do not have permission to perform this action"


class NotFoundError(AppError):
    status_code, code, message = 404, "NOT_FOUND", "Resource not found"


class ConflictError(AppError):
    status_code, code, message = 409, "CONFLICT", "Resource already exists"


class TooManyRequestsError(AppError):
    status_code, code, message = 429, "TOO_MANY_REQUESTS", "Too many requests"

    def __init__(self, message: str | None = None, retry_after: int | None = None):
        super().__init__(message, headers={"Retry-After": str(retry_after)} if retry_after else None)
