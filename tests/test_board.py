import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.board_support import board_server, read_probe_sounds


def ticket(ticket_id=1, *, session_id=1, beat=2, touch_id=11, policy='guaranteed', voices=None):
    if voices is None:
        voices = [
            {'touch_id': 11, 'channel': 1, 'bend_cents': 20},
            {'touch_id': 12, 'channel': 1, 'bend_cents': 20},
        ]
    return {
        'ticket_id': ticket_id,
        'session_id': session_id,
        'beat': beat,
        'touch_id': touch_id,
        'policy': policy,
        'voices': voices,
    }


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory(prefix='board-test-'))
        self.path = Path(self.directory) / 'board.sqlite3'
        self.client = self.enterContext(board_server(self.path))

    def test_load_play_and_receipt_lifecycle(self):
        loaded = self.client.post('/board_load', ticket=ticket())
        self.assertEqual(loaded, {'ticket_id': 1, 'status': 'loaded'})

        status, payload = self.client.call('/board_receipt', query={'ticket_id': 1})
        self.assertEqual(status, 202)
        self.assertEqual(payload['error']['code'], 'board_receipt_pending')

        receipt = self.client.post('/board_play', ticket_id=1)
        self.assertEqual(set(receipt), {'board_receipt_id', 'ticket_id', 'session_id', 'beat', 'voices'})
        self.assertEqual(receipt['board_receipt_id'], 1)
        self.assertEqual(receipt['voices'], ticket()['voices'])
        # Replaying play and receipt never creates a second sounding.
        self.assertEqual(self.client.post('/board_play', ticket_id=1), receipt)
        self.assertEqual(self.client.get('/board_receipt', ticket_id=1), receipt)
        sounds = read_probe_sounds(self.path)
        self.assertEqual(len(sounds), 1)
        self.assertEqual(sounds[0]['voices'], ticket()['voices'])

    def test_empty_members_still_sound_once(self):
        self.client.post('/board_load', ticket=ticket(
            policy='board_order',
            voices=[{'touch_id': 11, 'channel': 1, 'bend_cents': 20}],
        ))
        self.client.post('/board_release', ticket_id=1, request_id=5)
        receipt = self.client.post('/board_play', ticket_id=1)
        self.assertEqual(receipt['voices'], [])
        self.assertEqual(self.client.post('/board_play', ticket_id=1), receipt)
        sounds = read_probe_sounds(self.path)
        self.assertEqual(len(sounds), 1)
        self.assertEqual(sounds[0], {'ticket_id': 1, 'session_id': 1, 'beat': 2, 'voices': []})

    def test_reload_same_content_conflict_on_change(self):
        original = ticket()
        self.assertEqual(self.client.post('/board_load', ticket=original)['status'], 'loaded')
        changed = ticket(voices=[{'touch_id': 11, 'channel': 2, 'bend_cents': 20},
                                 {'touch_id': 12, 'channel': 1, 'bend_cents': 20}])
        status, payload = self.client.call('/board_load', body={'ticket': changed})
        self.assertEqual(status, 409)
        self.assertEqual(payload['error']['code'], 'ticket_conflict')
        # Identical content is accepted idempotently even after ordering changes in encoding.
        again = json.loads(json.dumps(original))
        again['voices'] = list(reversed(again['voices']))
        self.assertEqual(self.client.post('/board_load', ticket=again)['status'], 'loaded')

    def test_unknown_ticket_routes(self):
        status, payload = self.client.call('/board_play', body={'ticket_id': 99})
        self.assertEqual((status, payload['error']['code']), (404, 'ticket_not_found'))
        status, payload = self.client.call('/board_receipt', query={'ticket_id': 99})
        self.assertEqual((status, payload['error']['code']), (404, 'ticket_not_found'))
        status, payload = self.client.call('/board_release', body={'ticket_id': 99, 'request_id': 1})
        self.assertEqual((status, payload['error']['code']), (404, 'ticket_not_found'))

    def test_board_order_release_arbitration(self):
        self.client.post('/board_load', ticket=ticket(policy='board_order'))
        early = self.client.post('/board_release', ticket_id=1, request_id=7)
        self.assertEqual(early['stop_side'], 'before')
        # A second request id on the same ticket is a conflict; same id retries.
        status, payload = self.client.call('/board_release', body={'ticket_id': 1, 'request_id': 8})
        self.assertEqual(status, 409)
        self.assertEqual(payload['error']['code'], 'release_request_conflict')
        self.assertEqual(self.client.post('/board_release', ticket_id=1, request_id=7), early)

        receipt = self.client.post('/board_play', ticket_id=1)
        self.assertEqual([voice['touch_id'] for voice in receipt['voices']], [12])
        # Release arriving after the first sounding is recorded on the after side.
        with TemporaryDirectory(prefix='board-after-') as folder:
            path = Path(folder) / 'board.sqlite3'
            with board_server(path) as other:
                other.post('/board_load', ticket=ticket(ticket_id=2, policy='board_order'))
                other.post('/board_play', ticket_id=2)
                late = other.post('/board_release', ticket_id=2, request_id=7)
                self.assertEqual(late['stop_side'], 'after')
                self.assertEqual(other.get('/board_receipt', ticket_id=2)['voices'], ticket()['voices'])

    def test_invalid_ticket_shape(self):
        status, payload = self.client.call('/board_load', body={'ticket': {'ticket_id': 1}})
        self.assertEqual(status, 400)
        self.assertEqual(payload['error']['code'], 'invalid_request')
        status, payload = self.client.call(
            '/board_load',
            body={'ticket': ticket(voices=[{'touch_id': 11, 'channel': 9, 'bend_cents': 20},
                                           {'touch_id': 12, 'channel': 1, 'bend_cents': 20}])},
        )
        self.assertEqual(status, 400)


if __name__ == '__main__':
    unittest.main()
