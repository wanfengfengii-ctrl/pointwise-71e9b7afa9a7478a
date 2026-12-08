import json

from desk.storage import BusinessError
from examples.board_probe import record_sound
from play.board_store import BoardStore, require_int
from play.tickets import POLICIES, normalize_voices, validate_voice_list


_TICKET_FIELDS = {'ticket_id', 'session_id', 'beat', 'touch_id', 'policy', 'voices'}
_RECEIPT_FIELDS = {'board_receipt_id', 'ticket_id', 'session_id', 'beat', 'voices'}


class BoardService:
    def __init__(self, store: BoardStore):
        self.store = store
        store.initialize()

    def _row(self, db, ticket_id):
        row = db.execute('SELECT * FROM board_tickets WHERE ticket_id = ?', (ticket_id,)).fetchone()
        if row is None:
            raise BusinessError(404, 'ticket_not_found', 'continuation ticket was not found on this board')
        return row

    @staticmethod
    def _parse_ticket(ticket):
        try:
            if not isinstance(ticket, dict) or set(ticket) != _TICKET_FIELDS:
                raise BusinessError(400, 'invalid_request',
                                    'ticket must contain exactly ' + ', '.join(sorted(_TICKET_FIELDS)))
            for field in ('ticket_id', 'session_id', 'beat', 'touch_id'):
                require_int(ticket[field], field)
            if ticket['policy'] not in POLICIES:
                raise BusinessError(400, 'invalid_request', 'policy must be guaranteed or board_order')
            voices = ticket['voices']
            validate_voice_list(voices)
            if ticket['touch_id'] not in {voice['touch_id'] for voice in voices}:
                raise BusinessError(400, 'invalid_request', 'designated touch must be one of the ticket voices')
        except ValueError as error:
            if isinstance(error, BusinessError):
                raise
            raise BusinessError(400, 'invalid_request', str(error)) from error
        return ticket

    def board_load(self, ticket):
        ticket = self._parse_ticket(ticket)
        payload = json.dumps(ticket, sort_keys=True)
        signature = json.dumps({**ticket, 'voices': normalize_voices(ticket['voices'])}, sort_keys=True)
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM board_tickets WHERE ticket_id = ?', (ticket['ticket_id'],)).fetchone()
            if row is not None:
                stored = json.loads(row['planned_voices'])
                stored_signature = json.dumps({**stored, 'voices': normalize_voices(stored['voices'])}, sort_keys=True)
                if stored_signature != signature:
                    raise BusinessError(409, 'ticket_conflict', 'ticket was already loaded with different content')
                return {'ticket_id': ticket['ticket_id'], 'status': row['status']}
            db.execute(
                '''INSERT INTO board_tickets
                   (ticket_id, session_id, beat, touch_id, policy, planned_voices, status)
                   VALUES (?, ?, ?, ?, ?, ?, 'loaded')''',
                (
                    ticket['ticket_id'], ticket['session_id'], ticket['beat'], ticket['touch_id'],
                    ticket['policy'], payload,
                ),
            )
        return {'ticket_id': ticket['ticket_id'], 'status': 'loaded'}

    @staticmethod
    def _receipt(row):
        receipt = json.loads(row['receipt'])
        if set(receipt) != _RECEIPT_FIELDS:
            raise RuntimeError('stored receipt has an unexpected shape')
        return receipt

    @staticmethod
    def _sounding_voices(row):
        ticket = json.loads(row['planned_voices'])
        voices = normalize_voices(ticket['voices'])
        if ticket['policy'] == 'board_order' and row['release_side'] == 'before':
            voices = [voice for voice in voices if voice['touch_id'] != ticket['touch_id']]
        return voices

    def board_play(self, ticket_id):
        require_int(ticket_id, 'ticket_id')
        with self.store.transaction() as db:
            row = self._row(db, ticket_id)
            if row['receipt'] is not None:
                return self._receipt(row)
            voices = self._sounding_voices(row)
            receipt_id = (db.execute('SELECT COALESCE(MAX(board_receipt_id), 0) + 1 FROM board_tickets').fetchone()[0])
            receipt = {
                'board_receipt_id': receipt_id,
                'ticket_id': row['ticket_id'],
                'session_id': row['session_id'],
                'beat': row['beat'],
                'voices': voices,
            }
            db.execute(
                '''UPDATE board_tickets
                   SET status = 'played', board_receipt_id = ?, receipt = ?,
                       release_side = COALESCE(release_side, 'after')
                   WHERE ticket_id = ?''',
                (receipt_id, json.dumps(receipt, sort_keys=True), ticket_id),
            )
            record_sound(
                db,
                ticket_id=row['ticket_id'],
                session_id=row['session_id'],
                beat=row['beat'],
                voices=voices,
            )
            return receipt

    def board_receipt(self, ticket_id):
        require_int(ticket_id, 'ticket_id')
        with self.store.transaction(write=False) as db:
            row = self._row(db, ticket_id)
            if row['receipt'] is None:
                raise BusinessError(202, 'board_receipt_pending', 'board has not produced the first sounding yet')
            return self._receipt(row)

    def board_resolve_receipt(self, board_receipt_id):
        require_int(board_receipt_id, 'board_receipt_id')
        with self.store.transaction(write=False) as db:
            row = db.execute(
                'SELECT ticket_id FROM board_tickets WHERE board_receipt_id = ?', (board_receipt_id,),
            ).fetchone()
            if row is None:
                raise BusinessError(404, 'receipt_not_found', 'no board receipt uses this id')
            return {'board_receipt_id': board_receipt_id, 'ticket_id': row['ticket_id']}

    def board_release(self, ticket_id, request_id):
        require_int(ticket_id, 'ticket_id')
        require_int(request_id, 'request_id')
        with self.store.transaction() as db:
            row = self._row(db, ticket_id)
            if row['release_request_id'] is not None:
                if row['release_request_id'] != request_id:
                    raise BusinessError(409, 'release_request_conflict', 'ticket already has another release request')
                return {
                    'ticket_id': ticket_id,
                    'request_id': request_id,
                    'stop_side': row['release_side'],
                }
            policy = json.loads(row['planned_voices'])['policy']
            # Only board_order lets an early release win the race; guaranteed
            # keeps every planned member through the first sounding.
            if policy == 'board_order' and row['status'] == 'loaded':
                side = 'before'
            else:
                side = 'after'
            db.execute(
                'UPDATE board_tickets SET release_request_id = ?, release_side = ? WHERE ticket_id = ?',
                (request_id, side, ticket_id),
            )
            return {'ticket_id': ticket_id, 'request_id': request_id, 'stop_side': side}
