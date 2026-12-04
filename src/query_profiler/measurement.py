from dataclasses import dataclass
import re
from time import perf_counter_ns
from typing import Any, Callable, Optional, Sequence


@dataclass(frozen=True)
class QueryObservation:
    statement_kind: str
    execute_ns: int
    fetch_ns: Optional[int]
    rows_returned: int
    rows_affected: Optional[int]

    def __post_init__(self) -> None:
        if not isinstance(self.statement_kind, str) or not self.statement_kind.strip():
            raise ValueError("statement_kind must be a non-empty string")
        for name in ("execute_ns", "fetch_ns", "rows_returned", "rows_affected"):
            value = getattr(self, name)
            optional = name in {"fetch_ns", "rows_affected"}
            if value is None and optional:
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.fetch_ns is None and self.rows_returned != 0:
            raise ValueError("rows_returned requires a fetch phase")

    @property
    def client_elapsed_ns(self) -> int:
        """Combined execute and fetch time observed by this client."""
        return self.execute_ns + (self.fetch_ns or 0)

    @property
    def fetch_ns_per_returned_row(self) -> Optional[float]:
        """Return client fetch time per row, or None when no rows were returned."""
        if self.fetch_ns is None or self.rows_returned == 0:
            return None
        return self.fetch_ns / self.rows_returned

    @property
    def execute_ns_per_affected_row(self) -> Optional[float]:
        """Return execute time per affected row when a positive count exists."""
        if self.rows_affected is None or self.rows_affected <= 0:
            return None
        return self.execute_ns / self.rows_affected


def _statement_kind(sql: str) -> str:
    remaining = sql.lstrip()
    while remaining.startswith(("--", "/*")):
        if remaining.startswith("--"):
            _, separator, remaining = remaining.partition("\n")
            if not separator:
                remaining = ""
        else:
            end = remaining.find("*/", 2)
            if end < 0:
                raise ValueError("sql has an unterminated leading comment")
            remaining = remaining[end + 2 :]
        remaining = remaining.lstrip()
    keyword = re.match(r"[A-Za-z]+", remaining)
    if keyword is None:
        raise ValueError("sql must start with a statement keyword")
    return keyword.group().upper()


def profile_query(
    connection: Any,
    sql: str,
    parameters: Sequence[Any] = (),
    *,
    clock: Callable[[], int] = perf_counter_ns,
) -> tuple[QueryObservation, list[Any]]:
    """Execute and fully fetch one DB-API query without committing it."""
    kind = _statement_kind(sql)
    cursor = connection.cursor()
    try:
        execute_started = clock()
        cursor.execute(sql, parameters)
        execute_ns = clock() - execute_started
        if execute_ns < 0:
            raise ValueError("clock must be monotonic")

        rows: list[Any] = []
        fetch_ns: Optional[int] = None
        has_result_set = cursor.description is not None
        if has_result_set:
            fetch_started = clock()
            rows = list(cursor.fetchall())
            fetch_ns = clock() - fetch_started
            if fetch_ns < 0:
                raise ValueError("clock must be monotonic")

        rowcount = cursor.rowcount
        observation = QueryObservation(
            statement_kind=kind,
            execute_ns=execute_ns,
            fetch_ns=fetch_ns,
            rows_returned=len(rows),
            rows_affected=(
                rowcount
                if not has_result_set and isinstance(rowcount, int) and rowcount >= 0
                else None
            ),
        )
        return observation, rows
    finally:
        cursor.close()
