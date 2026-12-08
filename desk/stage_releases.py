import json

from clock.releases import record_manual_stop_at
from desk.continuation import get_ticket
from desk.storage import BusinessError, PendingAcknowledgement
from play.voices import active_voices


def _request_row(db, ticket_id, request_id):
    return db.execute(
        'SELECT * FROM stage_release_requests WHERE ticket_id = ? AND request_id = ?',
        (ticket_id, request_id),
    ).fetchone()


def _bound_row(db, ticket_id):
    return db.execute(
        'SELECT * FROM stage_release_requests WHERE ticket_id = ? ORDER BY rowid LIMIT 1', (ticket_id,),
    ).fetchone()


def request_stage_release(db, ticket_id, request_id, client):
    ticket = get_ticket(db, ticket_id)

    bound = _bound_row(db, ticket_id)
    if bound is not None:
        if bound['request_id'] != request_id:
            raise BusinessError(409, 'release_request_conflict',
                                'request id is already bound to another stage release')
        row = _request_row(db, ticket_id, request_id)
        if row['status'] == 'confirmed':
            return json.loads(row['receipt'])
        raise PendingAcknowledgement(202, 'stage_release_pending', 'stage release is awaiting the continuation beat')

    if ticket.status == 'settled':
        raise BusinessError(409, 'ticket_settled',
                            'settled ticket takes new releases through the regular release path')

    attack_active = any(voice.attack.touch_id == ticket.touch_id for voice in active_voices(db, ticket.session_id))
    if not attack_active and ticket.policy != 'board_order':
        raise BusinessError(409, 'voice_not_active', 'designated touch is not sounding in this session')
    db.execute(
        'INSERT INTO stage_release_requests (request_id, ticket_id, session_id, status) VALUES (?, ?, ?, ?)',
        (request_id, ticket_id, ticket.session_id, 'pending'),
    )

    # When a board is paired, let it arbitrate the reception order. The board
    # answers 'before' only for a board_order ticket whose release wins the race;
    # a guaranteed ticket always answers 'after'. An unreachable board is retried.
    if client is not None:
        try:
            status, payload = client.post('/board_release', ticket_id=ticket_id, request_id=request_id)
        except Exception:
            status, payload = None, None
        if status == 200 and payload.get('stop_side') == 'before' and attack_active:
            attack = next(
                voice.attack
                for voice in active_voices(db, ticket.session_id)
                if voice.attack.touch_id == ticket.touch_id
            )
            record_manual_stop_at(db, attack, ticket.beat)
            # The ticket stays issued until the board's first sounding is verified at /beat.
        # Failures and non-before answers are retried/settled along the normal evidence path.

    raise PendingAcknowledgement(202, 'stage_release_pending', 'stage release is awaiting the continuation beat')


def stage_release_receipt(db, ticket_id, request_id):
    get_ticket(db, ticket_id)
    row = _request_row(db, ticket_id, request_id)
    if row is None:
        raise BusinessError(404, 'release_request_not_found', 'stage release request was not found')
    if row['status'] == 'pending':
        raise PendingAcknowledgement(202, 'stage_release_pending', 'stage release is awaiting the continuation beat')
    return json.loads(row['receipt'])
