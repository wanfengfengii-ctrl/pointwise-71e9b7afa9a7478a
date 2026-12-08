import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from demo import Client
from desk.http import serve
from desk.service import RehearsalService
from desk.storage import RehearsalStore


def error(response):
    return response[0], response[1]['error']['code']


class UnreachableBoardTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory(prefix='board-down-'))
        self.path = Path(self.directory) / 'desk.sqlite3'
        # Nothing listens on this port.
        service = RehearsalService(RehearsalStore(self.path), board_url='http://127.0.0.1:59999')
        self.server = serve(service)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()
        self.client = Client(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def _stage(self):
        edition = self.client.post('/freeze', title='t', notes=[
            {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 20, '2': 20}},
            {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 20, '2': 20, '3': 20}},
        ])['edition_id']
        session = self.client.post('/open', edition_id=edition)['session_id']
        first = self.client.post('/beat', session_id=session, beat=1)
        touch = first['frame']['voices'][0]['touch_id']
        ticket = self.client.post('/stage', session_id=session, touch_id=touch)
        return session, ticket

    def test_pending_answers_without_phantom_output(self):
        session, ticket = self._stage()
        self.assertEqual(
            error(self.client.call('/stage_release',
                                   body={'ticket_id': ticket['ticket_id'], 'request_id': 9})),
            (202, 'stage_release_pending'),
        )
        # The request was committed despite the unreachable board.
        self.assertEqual(
            error(self.client.call('/stage_release',
                                   body={'ticket_id': ticket['ticket_id'], 'request_id': 9})),
            (202, 'stage_release_pending'),
        )
        self.assertEqual(
            error(self.client.call('/beat', body={
                'session_id': session, 'beat': 2, 'board_receipt_id': 1,
            })),
            (202, 'continuation_pending'),
        )
        # Status remains queryable without side effects.
        status = self.client.get('/stage_status', ticket_id=ticket['ticket_id'])
        self.assertEqual(status['status'], 'issued')
        self.assertIsNone(status['board_receipt'])
        # Closing stays blocked while the ticket is unresolved.
        self.assertEqual(
            error(self.client.call('/close', body={'session_id': session})),
            (409, 'continuation_pending'),
        )


if __name__ == '__main__':
    unittest.main()
