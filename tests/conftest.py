from contextlib import contextmanager
from typing import Any


class FakeMappingResult:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def one(self):
        if len(self._rows) != 1:
            raise AssertionError(f"Expected 1 row, got {len(self._rows)}")
        return self._rows[0]

    def one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        if not self._rows:
            return None
        first_val = next(iter(self._rows[0].values()))
        return first_val

    def scalar_one_or_none(self):
        return self.scalar()


class FakeConnection:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.dialect = type("Dialect", (), {"name": "postgresql"})()

    def execute(self, statement, params=None):
        sql = str(statement)
        bound = dict(params or {})
        self.calls.append((sql, bound))
        rows = self._handler(sql, bound)
        return FakeMappingResult(rows)

    def close(self):
        return None


class FakeEngine:
    def __init__(self, handler):
        self._handler = handler
        self.connections: list[FakeConnection] = []
        self.dialect = type("Dialect", (), {"name": "postgresql"})()

    @contextmanager
    def connect(self):
        conn = FakeConnection(self._handler)
        self.connections.append(conn)
        yield conn

    @contextmanager
    def begin(self):
        conn = FakeConnection(self._handler)
        self.connections.append(conn)
        yield conn
