"""End-to-end continuation demo over two loopback JSON services.

The desk (beat controller) and the sound board each own a database. The script
exercises the published guaranteed policy end to end, including a lost board
reply through the discard proxy and a process reopen against the original DBs.
"""

import json
import sqlite3
from contextlib import contextmanager
from http.client import HTTPConnection, RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from demo import Client
from desk.http import serve as desk_serve
from desk.service import RehearsalService
from desk.storage import RehearsalStore
from examples.board_probe import discard_success_reply
from play.board import serve as board_serve
from play.board_service import BoardService
from play.board_store import BoardStore


SCORE = {
    'title': '同路续音',
    'notes': [
        {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 20, '2': 20}},
        {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 20, '2': 20, '3': 20}},
    ],
}


@contextmanager
def _server(serve, service):
    server = serve(service)
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        yield Client(server.server_port)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def board_service(path):
    with _server(board_serve, BoardService(BoardStore(path))) as client:
        yield client


@contextmanager
def desk_service(path, board_port):
    service = RehearsalService(RehearsalStore(path), board_url=f'http://127.0.0.1:{board_port}')
    with _server(desk_serve, service) as client:
        yield client


def _read_sounds(path):
    with sqlite3.connect(path) as db:
        rows = db.execute('SELECT payload FROM probe_sound ORDER BY event_id')
        return [json.loads(row[0]) for row in rows]


def _guaranteed_flow(folder):
    desk_db = Path(folder) / 'desk.sqlite3'
    board_db = Path(folder) / 'board.sqlite3'

    with board_service(board_db) as board:
        with desk_service(desk_db, board.port) as desk:
            edition = desk.post('/freeze', **SCORE)['edition_id']
            session = desk.post('/open', edition_id=edition)['session_id']
            first = desk.post('/beat', session_id=session, beat=1)
            touches = {voice['note_id']: voice['touch_id'] for voice in first['frame']['voices']}
            ticket = desk.post('/stage', session_id=session, touch_id=touches['P'])
            board.post('/board_load', ticket=ticket)

            # The operator's release is registered before the board first sounds.
            status, _ = desk.call('/stage_release',
                                  body={'ticket_id': ticket['ticket_id'], 'request_id': 701})
            assert status == 202

            # First sounding goes through the proxy that drops the success reply.
            with discard_success_reply(board.port) as proxy_port:
                connection = HTTPConnection('127.0.0.1', proxy_port, timeout=5)
                connection.request('POST', '/board_play',
                                   body=json.dumps({'ticket_id': ticket['ticket_id']}),
                                   headers={'Content-Type': 'application/json'})
                try:
                    connection.getresponse()
                except RemoteDisconnected:
                    pass

            receipt = board.get('/board_receipt', ticket_id=ticket['ticket_id'])

            # Advancing past the continuation beat without evidence stays pending.
            pending, _ = desk.call('/beat', body={'session_id': session, 'beat': 3})
            assert pending == 202
            second = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            assert second['frame']['board_receipt_id'] == receipt['board_receipt_id']
            confirmed = desk.get('/stage_status', ticket_id=ticket['ticket_id'])['release_receipt']
            assert confirmed['stop_side'] == 'after'

    # Reopen both processes against their original databases and continue.
    with board_service(board_db) as board:
        with desk_service(desk_db, board.port) as desk:
            replay = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            assert replay['frame'] == second['frame']
            third = desk.post('/beat', session_id=session, beat=3)
            assert [voice['note_id'] for voice in third['frame']['voices']] == ['Q']
            desk.post('/beat', session_id=session, beat=4)
            report_id = desk.post('/close', session_id=session)['report_id']
            report = desk.get('/report', report_id=report_id)

    sounds = _read_sounds(board_db)
    return {
        'second_beat_voices': sorted(voice['note_id'] for voice in second['frame']['voices']),
        'second_beat_channels': second['frame']['channels'],
        'stop_side': confirmed['stop_side'],
        'committed_soundings': len(sounds),
        'report_frame_beats': [event['beat'] for event in report['events']
                               if event['kind'] == 'frame'],
    }


def run():
    with TemporaryDirectory(prefix='continuation-demo-') as folder:
        result = _guaranteed_flow(folder)
        evidence = {
            'case_id': 'continuation.guaranteed.lost_reply_reopen',
            'expected': {
                'second_beat_voices': ['P', 'Q'],
                'second_beat_channels': {'1': 20},
                'stop_side': 'after',
                'committed_soundings': 1,
                'report_frame_beats': [1, 2, 3, 4],
            },
            'actual': result,
            'oracle': '续音拍须凭板端原执推进；失答不重响，重开后凭同号同参复领；P 在实响帧之后才停。',
        }
        print('POINTWISE_SCENARIO ' + json.dumps(evidence, ensure_ascii=False, sort_keys=True))
        assert result == evidence['expected'], evidence


if __name__ == '__main__':
    run()
