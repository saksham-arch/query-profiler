import sqlite3
import unittest

from query_profiler import QueryObservation, profile_query


class FakeClock:
    def __init__(self, values: list[int]) -> None:
        self.values = iter(values)

    def __call__(self) -> int:
        return next(self.values)


class FailingCursor:
    description = None
    rowcount = -1

    def __init__(self) -> None:
        self.closed = False

    def execute(self, sql: str, parameters: tuple[object, ...]) -> None:
        raise RuntimeError("database unavailable")

    def close(self) -> None:
        self.closed = True


class ResultCursor(FailingCursor):
    description = (("id",),)
    rowcount = 2

    def execute(self, sql: str, parameters: tuple[object, ...]) -> None:
        pass

    def fetchall(self) -> list[tuple[int]]:
        return [(1,), (2,)]


class UnknownRowcountCursor(FailingCursor):
    rowcount = None

    def execute(self, sql: str, parameters: tuple[object, ...]) -> None:
        pass


class FakeConnection:
    def __init__(self, cursor: FailingCursor) -> None:
        self._cursor = cursor

    def cursor(self) -> FailingCursor:
        return self._cursor


class QueryMeasurementTests(unittest.TestCase):
    def test_direct_observations_reject_invalid_metrics(self) -> None:
        invalid = (
            ("", 1, None, 0, None),
            ("  ", 1, None, 0, None),
            ("SELECT", -1, None, 0, None),
            ("SELECT", None, None, 0, None),
            ("SELECT", 1, True, 0, None),
            ("SELECT", 1, None, 1, None),
            ("SELECT", 1, 2, -1, None),
            ("UPDATE", 1, None, 0, -1),
        )
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                QueryObservation(*fields)

    def setUp(self) -> None:
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("CREATE TABLE events (id INTEGER, name TEXT)")
        self.connection.executemany("INSERT INTO events VALUES (?, ?)", [(1, "a"), (2, "b")])

    def tearDown(self) -> None:
        self.connection.close()

    def test_separates_execute_and_fetch_timings(self) -> None:
        observation, rows = profile_query(
            self.connection,
            "SELECT id FROM events ORDER BY id",
            clock=FakeClock([0, 10, 20, 35]),
        )
        self.assertEqual(rows, [(1,), (2,)])
        self.assertEqual(observation.statement_kind, "SELECT")
        self.assertEqual(observation.execute_ns, 10)
        self.assertEqual(observation.fetch_ns, 15)
        self.assertEqual(observation.client_elapsed_ns, 25)
        self.assertEqual(observation.rows_returned, 2)
        self.assertEqual(observation.fetch_ns_per_returned_row, 7.5)
        self.assertIsNone(observation.rows_affected)

    def test_reports_affected_rows_without_committing(self) -> None:
        observation, rows = profile_query(
            self.connection,
            "UPDATE events SET name = ? WHERE id = ?",
            ("changed", 1),
            clock=FakeClock([0, 8]),
        )
        self.assertEqual(rows, [])
        self.assertEqual(observation.rows_affected, 1)
        self.assertEqual(observation.execute_ns_per_affected_row, 8.0)
        self.assertIsNone(observation.fetch_ns)
        self.assertEqual(observation.client_elapsed_ns, 8)
        self.assertTrue(self.connection.in_transaction)

    def test_does_not_treat_result_rowcount_as_affected_rows(self) -> None:
        cursor = ResultCursor()
        observation, rows = profile_query(
            FakeConnection(cursor),
            "SELECT id FROM events",
            clock=FakeClock([0, 3, 4, 8]),
        )

        self.assertEqual(rows, [(1,), (2,)])
        self.assertEqual(observation.rows_returned, 2)
        self.assertIsNone(observation.rows_affected)
        self.assertIsNone(observation.execute_ns_per_affected_row)
        self.assertTrue(cursor.closed)

    def test_unknown_write_rowcount_remains_unset(self) -> None:
        cursor = UnknownRowcountCursor()
        observation, rows = profile_query(
            FakeConnection(cursor), "UPDATE events SET name = ?", ("changed",),
            clock=FakeClock([0, 3]),
        )

        self.assertEqual(rows, [])
        self.assertIsNone(observation.rows_affected)
        self.assertIsNone(observation.execute_ns_per_affected_row)
        self.assertTrue(cursor.closed)

    def test_boolean_driver_rowcount_is_not_reported_as_affected_rows(self) -> None:
        cursor = UnknownRowcountCursor()
        cursor.rowcount = True
        observation, _ = profile_query(
            FakeConnection(cursor), "UPDATE events SET name = ?", ("changed",),
            clock=FakeClock([0, 3]),
        )
        self.assertIsNone(observation.rows_affected)
        self.assertTrue(cursor.closed)

    def test_row_normalized_fetch_time_is_missing_for_empty_result(self) -> None:
        observation, rows = profile_query(
            self.connection,
            "SELECT id FROM events WHERE id = -1",
            clock=FakeClock([0, 2, 3, 8]),
        )
        self.assertEqual(rows, [])
        self.assertEqual(observation.fetch_ns, 5)
        self.assertIsNone(observation.fetch_ns_per_returned_row)
        self.assertIsNone(observation.execute_ns_per_affected_row)

    def test_rejects_empty_sql(self) -> None:
        with self.assertRaises(ValueError):
            profile_query(self.connection, "   ")

    def test_statement_kind_skips_leading_sql_comments(self) -> None:
        observation, rows = profile_query(
            self.connection,
            "  -- source: dashboard\n/* cached report */ SELECT id FROM events",
            clock=FakeClock([0, 2, 3, 5]),
        )
        self.assertEqual(observation.statement_kind, "SELECT")
        self.assertEqual(len(rows), 2)

    def test_rejects_comment_only_or_unterminated_sql(self) -> None:
        for sql in ("-- no statement", "/* no statement */", "/* unfinished"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                profile_query(self.connection, sql)

    def test_closes_cursor_when_execution_fails(self) -> None:
        cursor = FailingCursor()
        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            profile_query(FakeConnection(cursor), "SELECT 1", clock=FakeClock([0]))
        self.assertTrue(cursor.closed)


if __name__ == "__main__":
    unittest.main()
