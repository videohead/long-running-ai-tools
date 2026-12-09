class GatewayError(Exception):
    pass


class TaskNotFoundError(GatewayError):
    pass


class TaskAccessDeniedError(GatewayError):
    pass


class IdempotencyConflictError(GatewayError):
    pass


class BackendUnavailableError(GatewayError):
    def __init__(
        self,
        message: str,
        *,
        platform_task_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.platform_task_id = platform_task_id


class DatabaseUnavailableError(GatewayError):
    def __init__(
        self,
        message: str,
        *,
        platform_task_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.platform_task_id = platform_task_id
