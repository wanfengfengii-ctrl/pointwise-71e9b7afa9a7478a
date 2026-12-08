import unittest

from tests.board_support import paired_fixture


def error(response):
    return response[0], response[1]['error']['code']


def board_order_ticket(template):
    ticket = dict(template)
    ticket['policy'] = 'board_order'
    return ticket


class BoardOrderPolicyTests(unittest.TestCase):
    def _open_session(self, desk):
        edition = desk.post('/freeze', title='同路续音', notes=[
            {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 20, '2': 20}},
            {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 20, '2': 20, '3': 20}},
        ])['edition_id']
        session = desk.post('/open', edition_id=edition)['session_id']
        first = desk.post('/beat', session_id=session, beat=1)
        touches = {voice['note_id']: voice['touch_id'] for voice in first['frame']['voices']}
        ticket = desk.post('/stage', session_id=session, touch_id=touches['P'])
        # The desk publishes guaranteed; board_order is exercised by relabeling the
        # same ticket content, since the board implements both engines.
        return session, touches, ticket

    def test_early_release_sounds_without_designated_but_keeps_the_beat(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session, touches, ticket = self._open_session(desk)
            ticket_id = ticket['ticket_id']
            board.post('/board_load', ticket=board_order_ticket(ticket))

            # Release is accepted on the board before the first sounding.
            side = board.post('/board_release', ticket_id=ticket_id, request_id=31)
            self.assertEqual(side['stop_side'], 'before')
            # Register the same operator request at the desk; it records the before-side stop.
            self.assertEqual(
                error(desk.call('/stage_release', body={'ticket_id': ticket_id, 'request_id': 31})),
                (202, 'stage_release_pending'),
            )

            receipt = board.post('/board_play', ticket_id=ticket_id)
            self.assertEqual([voice['touch_id'] for voice in receipt['voices']], [touches['Q']])

            frame = desk.post('/beat', session_id=session, beat=2,
                              board_receipt_id=receipt['board_receipt_id'])
            self.assertEqual([voice['note_id'] for voice in frame['frame']['voices']], ['Q'])
            self.assertEqual(frame['frame']['channels'], {'1': 20})

            status = desk.get('/stage_status', ticket_id=ticket_id)
            self.assertEqual(status['status'], 'settled')
            confirmed = status['release_receipt']
            self.assertEqual(confirmed['stop_side'], 'before')
            self.assertLess(confirmed['release']['sequence'], frame['frame']['sequence'])
            self.assertEqual(confirmed['release']['touch_id'], touches['P'])

            # Beat 3 keeps only Q, then the session closes naturally.
            third = desk.post('/beat', session_id=session, beat=3)
            self.assertEqual([voice['note_id'] for voice in third['frame']['voices']], ['Q'])
            fourth = desk.post('/beat', session_id=session, beat=4)
            self.assertEqual(fourth['frame']['voices'], [])
            report_id = desk.post('/close', session_id=session)['report_id']
            report = desk.get('/report', report_id=report_id)
            release_events = [event for event in report['events'] if event['kind'] == 'release']
            self.assertEqual([(event['data']['touch_id'], event['data']['reason'])
                              for event in release_events],
                             [(touches['P'], 'manual'), (touches['Q'], 'natural')])
            beat_two = next(event for event in report['events']
                            if event['kind'] == 'frame' and event['beat'] == 2)
            self.assertEqual(beat_two['data']['board_receipt_id'], receipt['board_receipt_id'])
            self.assertEqual([voice['note_id'] for voice in beat_two['data']['voices']], ['Q'])

    def test_sounding_first_then_release_stops_after_the_frame(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session, touches, ticket = self._open_session(desk)
            ticket_id = ticket['ticket_id']
            board.post('/board_load', ticket=board_order_ticket(ticket))

            receipt = board.post('/board_play', ticket_id=ticket_id)
            self.assertEqual(sorted(voice['touch_id'] for voice in receipt['voices']),
                             sorted(touches.values()))
            side = board.post('/board_release', ticket_id=ticket_id, request_id=42)
            self.assertEqual(side['stop_side'], 'after')
            self.assertEqual(
                error(desk.call('/stage_release', body={'ticket_id': ticket_id, 'request_id': 42})),
                (202, 'stage_release_pending'),
            )

            frame = desk.post('/beat', session_id=session, beat=2,
                              board_receipt_id=receipt['board_receipt_id'])
            self.assertEqual(sorted(voice['note_id'] for voice in frame['frame']['voices']), ['P', 'Q'])
            confirmed = desk.get('/stage_status', ticket_id=ticket_id)['release_receipt']
            self.assertEqual(confirmed['stop_side'], 'after')
            self.assertGreater(confirmed['release']['sequence'], frame['frame']['sequence'])

            third = desk.post('/beat', session_id=session, beat=3)
            self.assertEqual([voice['note_id'] for voice in third['frame']['voices']], ['Q'])


if __name__ == '__main__':
    unittest.main()
