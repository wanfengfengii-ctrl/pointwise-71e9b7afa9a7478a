import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from demo import Client
from desk.http import serve as desk_serve
from desk.service import RehearsalService
from desk.storage import RehearsalStore
from play.board import serve as board_serve
from play.board_service import BoardService
from play.board_store import BoardStore


@contextmanager
def board_server(path):
    service = BoardService(BoardStore(path))
    with board_serve(service) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        worker.start()
        try:
            yield Client(server.server_port)
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def desk_with_board(path, board_port):
    service = RehearsalService(RehearsalStore(path), board_url=f'http://127.0.0.1:{board_port}')
    with desk_serve(service) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        worker.start()
        try:
            yield Client(server.server_port)
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def paired_fixture():
    with TemporaryDirectory(prefix='continuation-') as folder:
        desk_db = Path(folder) / 'desk.sqlite3'
        board_db = Path(folder) / 'board.sqlite3'
        with board_server(board_db) as board:
            with desk_with_board(desk_db, board.port) as desk:
                yield desk, board, desk_db, board_db


def read_probe_sounds(path):
    with sqlite3.connect(path) as db:
        rows = db.execute('SELECT payload FROM probe_sound ORDER BY event_id')
        return [json.loads(row[0]) for row in rows]


def continuation_score():
    return {
        'title': '同路续音',
        'notes': [
            {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 20, '2': 20}},
            {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 20, '2': 20, '3': 20}},
        ],
    }
