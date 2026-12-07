import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .recipes import Progress, Receipt


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=0.075)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute("PRAGMA secure_delete = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS checkpoint (
                credential TEXT PRIMARY KEY, expires INTEGER NOT NULL,
                updated INTEGER NOT NULL, progress TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outcome (
                credential TEXT NOT NULL REFERENCES checkpoint(credential) ON DELETE CASCADE,
                operation TEXT NOT NULL, seq INTEGER PRIMARY KEY, value TEXT NOT NULL,
                UNIQUE(credential, operation)
            );
        """)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def prune(self, now: int):
        self.db.execute("DELETE FROM checkpoint WHERE expires <= ?", (now,))

    def load(self, key: str, now: int) -> tuple[Progress, int] | None:
        row = self.db.execute(
            "SELECT progress, expires FROM checkpoint WHERE credential = ? AND expires > ?",
            (key, now),
        ).fetchone()
        return (Progress.model_validate_json(row[0]), row[1]) if row else None

    def _save(self, key: str, expires: int, now: int, progress: Progress):
        self.db.execute(
            """
            INSERT INTO checkpoint VALUES (?, ?, ?, ?)
            ON CONFLICT(credential) DO UPDATE SET updated=excluded.updated, progress=excluded.progress
        """,
            (key, expires, now, progress.model_dump_json()),
        )

    def save(
        self,
        key: str,
        expires: int,
        now: int,
        progress: Progress,
        outcomes: dict[str, Receipt] | None = None,
    ):
        with self.transaction():
            self._save(key, expires, now, progress)
            for operation, outcome in (outcomes or {}).items():
                self._remember_outcome(key, operation, outcome)

    def get_outcome(self, key: str, operation: str) -> Receipt | None:
        row = self.db.execute(
            "SELECT value FROM outcome WHERE credential = ? AND operation = ?",
            (key, operation),
        ).fetchone()
        return Receipt.model_validate_json(row[0]) if row else None

    def recent_outcomes(self, key: str) -> dict[str, Receipt]:
        rows = self.db.execute(
            "SELECT operation, value FROM outcome WHERE credential = ? ORDER BY seq",
            (key,),
        )
        return {operation: Receipt.model_validate_json(value) for operation, value in rows}

    def _remember_outcome(self, key: str, operation: str, outcome: Receipt):
        self.db.execute(
            "INSERT INTO outcome(credential, operation, value) VALUES (?, ?, ?) "
            "ON CONFLICT(credential, operation) DO NOTHING",
            (key, operation, outcome.model_dump_json()),
        )

    def commit(self, key: str, expires: int, now: int, operation: str, outcome: Receipt) -> Receipt:
        with self.transaction():
            original = self.get_outcome(key, operation)
            if original is not None:
                return original
            self._save(key, expires, now, outcome.after)
            self._remember_outcome(key, operation, outcome)
            self.db.execute(
                """
                DELETE FROM outcome WHERE credential = ? AND seq NOT IN
                  (SELECT seq FROM outcome WHERE credential = ? ORDER BY seq DESC LIMIT 32)
            """,
                (key, key),
            )
        return outcome

    def delete(self, key: str):
        self.db.execute("DELETE FROM checkpoint WHERE credential = ?", (key,))

    def close(self):
        self.db.close()
