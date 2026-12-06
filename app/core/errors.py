"""Domain errors.

The service layer knows nothing about HTTP. It raises these, and one set
of exception handlers in app/main.py turns every one of them into the same
response shape:

    {"detail": "<human readable message>", "code": "<MACHINE_READABLE_CODE>"}

Each subclass only has to pick a status code and an error code, so routers
no longer need a try/except block per endpoint.
"""


class AppError(Exception):
    status_code: int = 400
    code: str = "BAD_REQUEST"
    message: str = "Bad request"

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.message = message or self.message
        self.details = details
        self.headers = headers
        super().__init__(self.message)


# --- generic categories ---


class NotFoundError(AppError):
    status_code = 404
    code = "NOT_FOUND"
    message = "Resource not found"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "FORBIDDEN"
    message = "You are not allowed to perform this action"


class ConflictError(AppError):
    status_code = 409
    code = "CONFLICT"
    message = "The request conflicts with the current state"


class BusinessRuleError(AppError):
    """The request is well-formed but breaks a booking rule."""

    status_code = 400
    code = "BUSINESS_RULE_VIOLATION"


# --- booking rules ---


class AppointmentInPastError(BusinessRuleError):
    code = "APPOINTMENT_IN_PAST"
    message = "Cannot book an appointment in the past"


class OutsideWorkingHoursError(BusinessRuleError):
    code = "OUTSIDE_WORKING_HOURS"
    message = "The appointment does not fit within the professional's working hours"


class ProfessionalUnavailableError(BusinessRuleError):
    code = "PROFESSIONAL_UNAVAILABLE"
    message = "The professional is not available on this date"


class ServiceNotOfferedError(BusinessRuleError):
    code = "SERVICE_NOT_OFFERED"
    message = "This professional does not offer the requested service"


class CancellationCutoffError(BusinessRuleError):
    code = "CANCELLATION_CUTOFF"
    message = "Too close to the start time to change this appointment"


class AppointmentAlreadyStartedError(BusinessRuleError):
    code = "APPOINTMENT_ALREADY_STARTED"
    message = "This appointment has already started"


class AppointmentNotStartedError(BusinessRuleError):
    code = "APPOINTMENT_NOT_STARTED"
    message = "An appointment can only be completed or marked no-show after it starts"


class AppointmentOverlapError(ConflictError):
    code = "APPOINTMENT_OVERLAP"
    message = "This time slot overlaps with an existing appointment"


class InvalidStatusTransitionError(ConflictError):
    code = "INVALID_STATUS_TRANSITION"


class IdempotencyKeyReusedError(AppError):
    status_code = 422
    code = "IDEMPOTENCY_KEY_REUSED"
    message = "This Idempotency-Key was already used with a different request body"


class RateLimitExceededError(AppError):
    status_code = 429
    code = "RATE_LIMITED"
    message = "Too many requests, please slow down"
