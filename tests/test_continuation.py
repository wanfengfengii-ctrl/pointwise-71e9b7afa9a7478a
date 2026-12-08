import json
import unittest
from http.client import HTTPConnection, RemoteDisconnected
from urllib.parse import urlencode

from examples.board_probe import discard_success_reply
from tests.board_support import (
    board_server,
    desk_with_board,
    paired_fixture,
    read_probe_sounds,
)
from demo import Client


def error(response):
    return response[0], response[1]['error']['code']


class ContinuationFlowTests(unittest.TestCase):
    def _prepare(self, desk, board):
        edition = desk.post('/freeze', **{
            'title': '同路续音',
            'notes': [
                {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 20, '2': 20}},
                {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 20, '2': 20, '3': 20}},
            ],
        })['edition_id']
        session = desk.post('/open', edition_id=edition)['session_id']
        first = desk.post('/beat', session_id=session, beat=1)
        touches = {voice['note_id']: voice['touch_id'] for voice in first['frame']['voices']}
        ticket = desk.post('/stage', session_id=session, touch_id=touches['P'])
        self.assertEqual(ticket['beat'], 2)
        self.assertEqual(ticket['touch_id'], touches['P'])
        self.assertEqual(ticket['policy'], 'guaranteed')
        self.assertEqual(
            sorted(voice['touch_id'] for voice in ticket['voices']),
            sorted(touches.values()),
        )
        loaded = board.post('/board_load', ticket=ticket)
        self.assertEqual(loaded, {'ticket_id': ticket['ticket_id'], 'status': 'loaded'})
        return session, touches, ticket

    def test_full_guaranteed_flow_with_settlement_and_report(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session, touches, ticket = self._prepare(desk, board)
            ticket_id = ticket['ticket_id']

            # Same touch re-issues return the original ticket; another touch conflicts.
            again = desk.post('/stage', session_id=session, touch_id=touches['P'])
            self.assertEqual(again, ticket)
            self.assertEqual(
                error(desk.call('/stage', body={'session_id': session, 'touch_id': touches['Q']})),
                (409, 'ticket_already_issued'),
            )
            # The reserved beat rejects new changeovers.
            edition = desk.post('/freeze', title='换谱', notes=[
                {'note_id': 'R', 'start': 2, 'end': 3, 'bends': {'2': 10}},
            ])['edition_id']
            self.assertEqual(
                error(desk.call('/change', body={'session_id': session, 'edition_id': edition, 'beat': 2})),
                (409, 'beat_reserved_for_continuation'),
            )

            status = desk.get('/stage_status', ticket_id=ticket_id)
            self.assertEqual(status['status'], 'issued')
            self.assertIsNone(status['board_receipt'])
            self.assertIsNone(status['release_receipt'])

            # Ordinary releases and closing are suspended while the ticket is open.
            self.assertEqual(
                error(desk.call('/release', body={'session_id': session, 'touch_id': touches['P']})),
                (409, 'continuation_pending'),
            )
            self.assertEqual(
                error(desk.call('/close', body={'session_id': session})),
                (409, 'continuation_pending'),
            )

            # First sounding on the board.
            receipt = board.post('/board_play', ticket_id=ticket_id)
            status = desk.get('/stage_status', ticket_id=ticket_id)
            self.assertEqual(status['status'], 'sounding_confirmed')
            self.assertEqual(status['board_receipt'], receipt)

            # A continuation beat without the receipt id stays pending; later beats cannot pass either.
            self.assertEqual(
                error(desk.call('/beat', body={'session_id': session, 'beat': 2})),
                (202, 'continuation_pending'),
            )
            self.assertEqual(
                error(desk.call('/beat', body={'session_id': session, 'beat': 3})),
                (202, 'continuation_pending'),
            )

            # Register the designated release while evidence is confirmed.
            self.assertEqual(
                error(desk.call('/stage_release', body={'ticket_id': ticket_id, 'request_id': 77})),
                (202, 'stage_release_pending'),
            )
            # Same request id retries the same pending answer without duplicating state.
            self.assertEqual(
                error(desk.call('/stage_release', body={'ticket_id': ticket_id, 'request_id': 77})),
                (202, 'stage_release_pending'),
            )

            second = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            frame = second['frame']
            self.assertEqual(frame['board_receipt_id'], receipt['board_receipt_id'])
            self.assertEqual(
                sorted(voice['note_id'] for voice in frame['voices']), ['P', 'Q'],
            )
            self.assertEqual(frame['channels'], {'1': 20})
            self.assertEqual(second['attacks'], [])
            self.assertEqual(second['stops'], [])

            stage_status = desk.get('/stage_status', ticket_id=ticket_id)
            self.assertEqual(stage_status['status'], 'settled')
            confirmed = stage_status['release_receipt']
            self.assertEqual(confirmed['request_id'], 77)
            self.assertEqual(confirmed['board_receipt_id'], receipt['board_receipt_id'])
            self.assertEqual(confirmed['stop_side'], 'after')
            self.assertEqual(confirmed['release']['touch_id'], touches['P'])
            self.assertEqual(confirmed['release']['reason'], 'manual')
            self.assertGreater(confirmed['release']['sequence'], frame['sequence'])
            # Replaying the same stage_release request now returns the formal receipt.
            self.assertEqual(
                desk.post('/stage_release', ticket_id=ticket_id, request_id=77),
                confirmed,
            )

            # Replaying the continuation beat returns the identical frame; a wrong
            # receipt id cannot identify the original handling and stays pending.
            replay = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            self.assertEqual(replay['frame'], frame)
            self.assertEqual(
                error(desk.call('/beat', body={
                    'session_id': session, 'beat': 2, 'board_receipt_id': receipt['board_receipt_id'] + 1,
                })),
                (202, 'continuation_pending'),
            )

            # Beat 3 only carries Q on channel 1 at +20; beat 4 is Q's natural stop.
            third = desk.post('/beat', session_id=session, beat=3)
            self.assertEqual([(voice['note_id'], voice['channel'], voice['bend_cents'])
                              for voice in third['frame']['voices']], [('Q', 1, 20)])
            fourth = desk.post('/beat', session_id=session, beat=4)
            self.assertEqual(fourth['frame']['voices'], [])
            close = desk.post('/close', session_id=session)
            report = desk.get('/report', report_id=close['report_id'])

            events = report['events']
            frame_events = [event for event in events if event['kind'] == 'frame']
            beat_two = next(event for event in frame_events if event['beat'] == 2)
            self.assertEqual(beat_two['data']['board_receipt_id'], receipt['board_receipt_id'])
            self.assertEqual(
                sorted(voice['note_id'] for voice in beat_two['data']['voices']), ['P', 'Q'],
            )
            release_events = [event for event in events if event['kind'] == 'release']
            staged = next(event for event in release_events
                          if event['sequence'] == confirmed['release']['sequence'])
            self.assertEqual(staged['beat'], 2)
            self.assertEqual(staged['data']['touch_id'], touches['P'])
            self.assertGreater(staged['sequence'], beat_two['sequence'])
            natural = next(event for event in release_events if event['data']['reason'] == 'natural')
            self.assertEqual(natural['data']['touch_id'], touches['Q'])

            # The board recorded exactly one sounding.
            sounds = read_probe_sounds(board_db)
            self.assertEqual(len(sounds), 1)
            self.assertEqual(sounds[0]['ticket_id'], ticket_id)

    def test_no_release_settles_and_takes_regular_release_afterwards(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session, touches, ticket = self._prepare(desk, board)
            receipt = board.post('/board_play', ticket_id=ticket['ticket_id'])
            second = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            self.assertEqual(
                sorted(voice['note_id'] for voice in second['frame']['voices']), ['P', 'Q'],
            )
            self.assertEqual(desk.get('/stage_status', ticket_id=ticket['ticket_id'])['status'], 'settled')
            # New releases now follow the regular path and stay idempotently absent afterwards.
            stop = desk.post('/release', session_id=session, touch_id=touches['P'])
            self.assertEqual(stop['reason'], 'manual')
            self.assertEqual(
                error(desk.call('/release', body={'session_id': session, 'touch_id': touches['P']})),
                (409, 'voice_not_active'),
            )

    def test_lost_reply_then_reopen_and_reclaim(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session, touches, ticket = self._prepare(desk, board)
            ticket_id = ticket['ticket_id']
            board_port = board.port

            with discard_success_reply(board_port) as proxy_port:
                connection = HTTPConnection('127.0.0.1', proxy_port, timeout=5)
                connection.request(
                    'POST', '/board_play',
                    body=json.dumps({'ticket_id': ticket_id}),
                    headers={'Content-Type': 'application/json'},
                )
                with self.assertRaises(RemoteDisconnected):
                    connection.getresponse()

            # The board did commit the one and only sounding.
            sounds = read_probe_sounds(board_db)
            self.assertEqual(len(sounds), 1)

            # A guessed receipt id that the board cannot resolve stays pending (202),
            # never inventing a sounding. The real id is then reclaimed by query.
            self.assertEqual(
                error(desk.call('/beat', body={
                    'session_id': session, 'beat': 2,
                    'board_receipt_id': 424242,
                })),
                (202, 'continuation_pending'),
            )
            # The desk learns the real receipt id via the board's query endpoint.
            receipt = board.get('/board_receipt', ticket_id=ticket_id)
            second = desk.post('/beat', session_id=session, beat=2,
                               board_receipt_id=receipt['board_receipt_id'])
            self.assertEqual(
                sorted(voice['note_id'] for voice in second['frame']['voices']), ['P', 'Q'],
            )
            # Reclaiming again does not create another sounding.
            self.assertEqual(board.get('/board_receipt', ticket_id=ticket_id), receipt)
            self.assertEqual(len(read_probe_sounds(board_db)), 1)

            # Reopen both services against their original databases.
            with board_server(board_db) as reopened_board:
                self.assertEqual(reopened_board.get('/board_receipt', ticket_id=ticket_id), receipt)
                with desk_with_board(desk_db, reopened_board.port) as reopened_desk:
                    replay = reopened_desk.post('/beat', session_id=session, beat=2,
                                                board_receipt_id=receipt['board_receipt_id'])
                    self.assertEqual(replay['frame'], second['frame'])
                    reopened_desk.post('/beat', session_id=session, beat=3)
                    reopened_desk.post('/beat', session_id=session, beat=4)
                    report_id = reopened_desk.post('/close', session_id=session)['report_id']
                    report = reopened_desk.get('/report', report_id=report_id)
                    self.assertEqual(
                        [event['beat'] for event in report['events'] if event['kind'] == 'frame'],
                        [1, 2, 3, 4],
                    )

    def test_receipt_cross_session_returns_409_and_preserves_state(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            session_a, touches_a, ticket_a = self._prepare(desk, board)
            receipt_a = board.post('/board_play', ticket_id=ticket_a['ticket_id'])

            # Build a second independent session and ticket.
            edition = desk.post('/freeze', **{
                'title': '另一场',
                'notes': [
                    {'note_id': 'P', 'start': 1, 'end': 3, 'bends': {'1': 5, '2': 5}},
                    {'note_id': 'Q', 'start': 1, 'end': 4, 'bends': {'1': 5, '2': 5, '3': 5}},
                ],
            })['edition_id']
            session_b = desk.post('/open', edition_id=edition)['session_id']
            first_b = desk.post('/beat', session_id=session_b, beat=1)
            touch_b = first_b['frame']['voices'][0]['touch_id']
            ticket_b = desk.post('/stage', session_id=session_b, touch_id=touch_b)
            board.post('/board_load', ticket=ticket_b)

            # Presenting session A's receipt to session B must be rejected.
            self.assertEqual(
                error(desk.call('/beat', body={
                    'session_id': session_b, 'beat': 2,
                    'board_receipt_id': receipt_a['board_receipt_id'],
                })),
                (409, 'receipt_mismatch'),
            )
            # B's clock and voices are untouched.
            self.assertEqual(
                error(desk.call('/beat', body={'session_id': session_b, 'beat': 3})),
                (202, 'continuation_pending'),
            )
            receipt_b = board.post('/board_play', ticket_id=ticket_b['ticket_id'])
            frame_b = desk.post('/beat', session_id=session_b, beat=2,
                                board_receipt_id=receipt_b['board_receipt_id'])
            self.assertEqual(frame_b['frame']['channels'], {'1': 5})

    def test_unknown_routes_and_stage_preconditions(self):
        with paired_fixture() as (desk, board, desk_db, board_db):
            self.assertEqual(
                error(desk.call('/stage_status', query={'ticket_id': 999})),
                (404, 'ticket_not_found'),
            )
            edition = desk.post('/freeze', title='单音', notes=[
                {'note_id': 'P', 'start': 1, 'end': 2, 'bends': {'1': 20}},
            ])['edition_id']
            session = desk.post('/open', edition_id=edition)['session_id']
            first = desk.post('/beat', session_id=session, beat=1)
            touch = first['frame']['voices'][0]['touch_id']
            # P naturally stops on beat 2, so beat 2 is not continuable.
            self.assertEqual(
                error(desk.call('/stage', body={'session_id': session, 'touch_id': touch})),
                (409, 'beat_not_continuable'),
            )


if __name__ == '__main__':
    unittest.main()
