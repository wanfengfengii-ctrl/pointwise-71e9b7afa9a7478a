import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from desk.storage import BusinessError


class BoardStore:
    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    def initialize(self):
        schema = (Path(__file__).resolve().parent.parent / 'schema.sql').read_text(encoding='utf-8')
        with closing(self._connect()) as db:
            db.executescript('BEGIN IMMEDIATE;\n' + schema + '\nCOMMIT;')
            from examples.board_probe import initialize_recorder

            initialize_recorder(db)

    @contextmanager
    def transaction(self, *, write=True):
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise


def require_int(value, field):
    if type(value) is not int or value < 1:
        raise BusinessError(400, 'invalid_request', f'{field} must be a positive integer')
