from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from json import dumps

from psycopg import AsyncConnection, OperationalError
from psycopg.rows import dict_row

from task_platform.gateway.models import TaskEvent, TaskRecord


def advisory_key(subject_id: str, idempotency_key: str) -> int:
    digest = sha256(f"{subject_id}\0{idempotency_key}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def task_record(row: dict[str, object]) -> TaskRecord:
    values = dict(row)
    values["platform_task_id"] = str(values["platform_task_id"])
    if values["backend_run_id"] is not None:
        values["backend_run_id"] = str(values["backend_run_id"])
    return TaskRecord.model_validate(values)


def task_event(row: dict[str, object]) -> TaskEvent:
    values = dict(row)
    values["event_id"] = str(values["event_id"])
    values["platform_task_id"] = str(values["platform_task_id"])
    return TaskEvent.model_validate(values)


class PostgresTaskRepository:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    async def initialize(self) -> None:
        async with await self._connect() as connection:
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_tasks (
                    platform_task_id UUID PRIMARY KEY,
                    backend_run_id UUID NOT NULL UNIQUE,
                    actor_id TEXT NOT NULL,
                    subject_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    task JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    UNIQUE (subject_id, idempotency_key)
                )
                """
            )
            await connection.execute(
                "ALTER TABLE gateway_tasks ALTER COLUMN backend_run_id DROP NOT NULL"
            )
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_task_events (
                    event_id UUID PRIMARY KEY,
                    platform_task_id UUID NOT NULL REFERENCES gateway_tasks(platform_task_id),
                    event_type TEXT NOT NULL,
                    occurred_at TIMESTAMPTZ NOT NULL,
                    payload JSONB NOT NULL
                )
                """
            )
            await connection.execute(
                """
                CREATE INDEX IF NOT EXISTS gateway_task_events_task_time_idx
                ON gateway_task_events (platform_task_id, occurred_at, event_id)
                """
            )

    @asynccontextmanager
    async def admission_lock(
        self, subject_id: str, idempotency_key: str
    ) -> AsyncIterator[None]:
        async with await self._connect() as connection:
            await connection.execute(
                "SELECT pg_advisory_lock(%s)",
                (advisory_key(subject_id, idempotency_key),),
            )
            try:
                yield
            finally:
                try:
                    await connection.execute(
                        "SELECT pg_advisory_unlock(%s)",
                        (advisory_key(subject_id, idempotency_key),),
                    )
                except OperationalError:
                    # Session locks are released when the failed connection closes.
                    # Preserve the request's primary outage classification.
                    pass

    async def find_idempotent(
        self, subject_id: str, idempotency_key: str
    ) -> TaskRecord | None:
        async with await self._connect() as connection:
            cursor = await connection.execute(
                """
                SELECT platform_task_id, backend_run_id, actor_id, subject_id,
                       idempotency_key, request_digest, task, created_at
                FROM gateway_tasks
                WHERE subject_id = %s AND idempotency_key = %s
                """,
                (subject_id, idempotency_key),
            )
            row = await cursor.fetchone()
        return task_record(row) if row else None

    async def create(self, record: TaskRecord, event: TaskEvent) -> None:
        async with await self._connect() as connection:
            async with connection.transaction():
                await connection.execute(
                    """
                    INSERT INTO gateway_tasks (
                        platform_task_id, backend_run_id, actor_id, subject_id,
                        idempotency_key, request_digest, task, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    """,
                    (
                        record.platform_task_id,
                        record.backend_run_id,
                        record.actor_id,
                        record.subject_id,
                        record.idempotency_key,
                        record.request_digest,
                        record.task.model_dump_json(),
                        record.created_at,
                    ),
                )
                await connection.execute(
                    """
                    INSERT INTO gateway_task_events (
                        event_id, platform_task_id, event_type, occurred_at, payload
                    ) VALUES (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (
                        event.event_id,
                        event.platform_task_id,
                        event.event_type,
                        event.occurred_at,
                        dumps(event.payload),
                    ),
                )

    async def bind_backend(
        self, platform_task_id: str, backend_run_id: str, event: TaskEvent
    ) -> None:
        async with await self._connect() as connection:
            async with connection.transaction():
                await connection.execute(
                    """
                    UPDATE gateway_tasks
                    SET backend_run_id = %s
                    WHERE platform_task_id = %s AND backend_run_id IS NULL
                    """,
                    (backend_run_id, platform_task_id),
                )
                await connection.execute(
                    """
                    INSERT INTO gateway_task_events (
                        event_id, platform_task_id, event_type, occurred_at, payload
                    ) VALUES (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (
                        event.event_id,
                        event.platform_task_id,
                        event.event_type,
                        event.occurred_at,
                        dumps(event.payload),
                    ),
                )

    async def append_event(self, event: TaskEvent) -> None:
        async with await self._connect() as connection:
            await connection.execute(
                """
                INSERT INTO gateway_task_events (
                    event_id, platform_task_id, event_type, occurred_at, payload
                ) VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (
                    event.event_id,
                    event.platform_task_id,
                    event.event_type,
                    event.occurred_at,
                    dumps(event.payload),
                ),
            )

    async def get(self, platform_task_id: str) -> TaskRecord | None:
        async with await self._connect() as connection:
            cursor = await connection.execute(
                """
                SELECT platform_task_id, backend_run_id, actor_id, subject_id,
                       idempotency_key, request_digest, task, created_at
                FROM gateway_tasks
                WHERE platform_task_id = %s
                """,
                (platform_task_id,),
            )
            row = await cursor.fetchone()
        return task_record(row) if row else None

    async def list_events(self, platform_task_id: str) -> list[TaskEvent]:
        async with await self._connect() as connection:
            cursor = await connection.execute(
                """
                SELECT event_id, platform_task_id, event_type, occurred_at, payload
                FROM gateway_task_events
                WHERE platform_task_id = %s
                ORDER BY occurred_at, event_id
                """,
                (platform_task_id,),
            )
            rows = await cursor.fetchall()
        return [task_event(row) for row in rows]

    async def _connect(self) -> AsyncConnection[dict[str, object]]:
        return await AsyncConnection.connect(
            self.database_url,
            autocommit=True,
            row_factory=dict_row,
        )
