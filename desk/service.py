import json
from dataclasses import asdict

from clock.beats import start_clock
from clock.releases import record_release
from desk.board_client import BoardClient
from desk.changeovers import due_changeover, request_change
from desk.continuation import (
    advance_continuation,
    get_ticket,
    issue_ticket,
    session_ticket,
)
from desk.handoff import accept_decision, issue_offer, load_offer
from desk.sessions import open_session, require_open_session
from desk.stage_releases import request_stage_release
from desk.status import change_status
from desk.storage import (
    BusinessError,
    PendingAcknowledgement,
    RehearsalStore,
    require_positive_integer,
)
from play.cutover import advance_beat, start_playback
from review.closing import close_session
from review.reports import get_report
from score.drafts import read_draft
from score.editions import freeze_edition, get_edition
from score.proof import proof_draft


class RehearsalService:
    def __init__(self, store: RehearsalStore, board_url=None):
        self.store = store
        self.board = BoardClient(board_url) if board_url else None
        store.initialize()

    def freeze(self, title, notes):
        try:
            proof = proof_draft(read_draft(title, notes))
        except ValueError as error:
            raise BusinessError(400, 'invalid_score', str(error)) from error
        with self.store.transaction() as db:
            edition = freeze_edition(db, proof)
        return {'edition_id': edition.edition_id, 'proof': proof.to_dict()}

    def open(self, edition_id):
        require_positive_integer(edition_id, 'edition_id')
        with self.store.transaction() as db:
            edition = get_edition(db, edition_id)
            session = open_session(db, edition)
            position = start_clock(db, session.session_id)
            start_playback(db, session.session_id, edition)
        return {'session_id': session.session_id, 'edition_id': edition.edition_id, 'first_beat': position.next_beat}

    def change(self, session_id, edition_id, beat):
        require_positive_integer(session_id, 'session_id')
        require_positive_integer(edition_id, 'edition_id')
        require_positive_integer(beat, 'beat')
        with self.store.transaction() as db:
            edition = get_edition(db, edition_id)
            change = request_change(db, session_id, edition, beat)
            issue_offer(db, change, edition)
            return change_status(db, change.change_id)

    def release(self, session_id, touch_id):
        require_positive_integer(session_id, 'session_id')
        require_positive_integer(touch_id, 'touch_id')
        with self.store.transaction() as db:
            require_open_session(db, session_id)
            from desk.continuation import has_open_ticket

            if has_open_ticket(db, session_id):
                raise BusinessError(409, 'continuation_pending',
                                    'ordinary releases are suspended while a continuation ticket is open')
            return asdict(record_release(db, session_id, touch_id))

    def stage(self, session_id, touch_id):
        require_positive_integer(session_id, 'session_id')
        require_positive_integer(touch_id, 'touch_id')
        with self.store.transaction() as db:
            require_open_session(db, session_id)
            ticket = issue_ticket(db, session_id, touch_id)
            return ticket.to_payload()

    def stage_release(self, ticket_id, request_id):
        require_positive_integer(ticket_id, 'ticket_id')
        require_positive_integer(request_id, 'request_id')
        with self.store.transaction() as db:
            return request_stage_release(db, ticket_id, request_id, self.board)

    def stage_status(self, ticket_id):
        require_positive_integer(ticket_id, 'ticket_id')
        with self.store.transaction() as db:
            ticket = get_ticket(db, ticket_id)
            if ticket.status == 'issued' and self.board is not None:
                self._refresh_board_evidence(db, ticket)
            bound = db.execute(
                'SELECT receipt FROM stage_release_requests WHERE ticket_id = ? ORDER BY rowid LIMIT 1',
                (ticket_id,),
            ).fetchone()
            ticket = get_ticket(db, ticket_id)
            release_receipt = None
            if bound is not None and bound['receipt'] is not None:
                release_receipt = json.loads(bound['receipt'])
            return {
                'ticket': ticket.to_payload(),
                'status': ticket.status,
                'board_receipt': ticket.board_receipt,
                'release_receipt': release_receipt,
            }

    def _refresh_board_evidence(self, db, ticket):
        try:
            status, payload = self.board.get('/board_receipt', ticket_id=ticket.ticket_id)
        except Exception:
            return
        if status != 200:
            return
        from desk.continuation import _store_receipt, verify_receipt

        verify_receipt(db, ticket, payload)
        _store_receipt(db, ticket, payload)
        db.execute(
            "UPDATE continuation_tickets SET status = 'sounding_confirmed' WHERE ticket_id = ? AND status = 'issued'",
            (ticket.ticket_id,),
        )

    def beat(self, session_id, beat, board_receipt_id=None):
        require_positive_integer(session_id, 'session_id')
        require_positive_integer(beat, 'beat')
        if board_receipt_id is not None:
            require_positive_integer(board_receipt_id, 'board_receipt_id')
        with self.store.transaction() as db:
            require_open_session(db, session_id)
            ticket = session_ticket(db, session_id)
            if ticket is not None and ticket.status == 'settled' and beat == ticket.beat:
                if board_receipt_id is None:
                    raise BusinessError(409, 'receipt_required',
                                        'replaying the continuation beat needs its board receipt id')
                result = advance_continuation(db, ticket, board_receipt_id, self.board)
                return self._beat_payload(result)
            if ticket is not None and ticket.status != 'settled' and beat >= ticket.beat:
                if beat != ticket.beat or board_receipt_id is None:
                    raise PendingAcknowledgement(202, 'continuation_pending',
                                        'continuation beat needs its matching board receipt before advancing')
                result = advance_continuation(db, ticket, board_receipt_id, self.board)
                return self._beat_payload(result)
            change = due_changeover(db, session_id, beat)
            offer = load_offer(db, change) if change is not None else None
            result = advance_beat(db, session_id, beat, offer)
            if result.change is not None:
                accept_decision(db, result.change)
            return self._beat_payload(result)

    @staticmethod
    def _beat_payload(result):
        if isinstance(result, dict):
            payload = dict(result)
            payload.pop('ticket', None)
            return payload
        return asdict(result)

    def status(self, change_id):
        require_positive_integer(change_id, 'change_id')
        with self.store.transaction(write=False) as db:
            return change_status(db, change_id)

    def close(self, session_id):
        require_positive_integer(session_id, 'session_id')
        with self.store.transaction() as db:
            report = close_session(db, session_id)
            return {'session_id': session_id, 'report_id': report.report_id}

    def report(self, report_id):
        require_positive_integer(report_id, 'report_id')
        with self.store.transaction(write=False) as db:
            return asdict(get_report(db, report_id))
