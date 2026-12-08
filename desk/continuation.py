import json
from dataclasses import dataclass

from clock.attacks import get_attack
from clock.beats import beat_position
from clock.releases import read_releases, record_manual_stop_at
from desk.changeovers import has_pending_change
from desk.sessions import require_open_session
from desk.storage import BusinessError, PendingAcknowledgement
from play.channels import emit_beat
from play.tickets import PUBLISHED_POLICY, planned_voices
from play.voices import active_voices


@dataclass(frozen=True)
class Ticket:
    ticket_id: int
    session_id: int
    beat: int
    touch_id: int
    policy: str
    planned_voices: list
    status: str
    board_receipt_id: int | None
    board_receipt: dict | None
    frame_sequence: int | None
    release_sequence: int | None

    def to_payload(self):
        return {
            'ticket_id': self.ticket_id,
            'session_id': self.session_id,
            'beat': self.beat,
            'touch_id': self.touch_id,
            'policy': self.policy,
            'voices': self.planned_voices,
        }


def _read_ticket(row) -> Ticket:
    return Ticket(
        ticket_id=row['ticket_id'],
        session_id=row['session_id'],
        beat=row['beat'],
        touch_id=row['touch_id'],
        policy=row['policy'],
        planned_voices=json.loads(row['planned_voices']),
        status=row['status'],
        board_receipt_id=row['board_receipt_id'],
        board_receipt=json.loads(row['board_receipt']) if row['board_receipt'] is not None else None,
        frame_sequence=row['frame_sequence'],
        release_sequence=row['release_sequence'],
    )


def get_ticket(db, ticket_id) -> Ticket:
    row = db.execute('SELECT * FROM continuation_tickets WHERE ticket_id = ?', (ticket_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'ticket_not_found', 'continuation ticket was not found')
    return _read_ticket(row)


def session_ticket(db, session_id) -> Ticket | None:
    row = db.execute(
        'SELECT * FROM continuation_tickets WHERE session_id = ? ORDER BY ticket_id', (session_id,),
    ).fetchone()
    return _read_ticket(row) if row else None


def issue_ticket(db, session_id, touch_id) -> Ticket:
    session = require_open_session(db, session_id)
    position = beat_position(db, session_id)
    target_beat = position.next_beat

    existing = session_ticket(db, session_id)
    if existing is not None:
        if existing.touch_id == touch_id:
            return existing
        raise BusinessError(409, 'ticket_already_issued', 'this session already has a continuation ticket')

    attack = get_attack(db, session_id, touch_id)
    if attack is None:
        raise BusinessError(409, 'voice_not_active', 'designated touch is not sounding in this session')
    voices = active_voices(db, session_id)
    designated = next((voice for voice in voices if voice.attack.touch_id == touch_id), None)
    if designated is None:
        raise BusinessError(409, 'voice_not_active', 'designated touch is not sounding in this session')
    if designated.note.end <= target_beat:
        raise BusinessError(409, 'beat_not_continuable', 'designated touch must still sound past the next beat')
    if any(voice.note.start == target_beat or voice.note.end == target_beat for voice in voices):
        raise BusinessError(409, 'beat_not_continuable', 'the next beat has a natural start or stop')
    pending = _pending_starts(db, session_id)
    if any(start == target_beat for start in pending):
        raise BusinessError(409, 'beat_not_continuable', 'the next beat has a scheduled start')
    if has_pending_change(db, session_id):
        raise BusinessError(409, 'beat_not_continuable', 'a pending changeover occupies the next beat')

    members = planned_voices(voices, target_beat)
    row = db.execute(
        '''INSERT INTO continuation_tickets
           (session_id, beat, touch_id, policy, planned_voices, status)
           VALUES (?, ?, ?, ?, ?, 'issued')''',
        (session_id, target_beat, touch_id, PUBLISHED_POLICY, json.dumps(members)),
    )
    return get_ticket(db, row.lastrowid)


def _pending_starts(db, session_id):
    from play.cutover import playback_state

    return [entry.note.start for entry in playback_state(db, session_id).pending]


def reserve_beat(db, session_id, target_beat):
    """Block ordinary change requests that would share a continuation beat."""
    ticket = session_ticket(db, session_id)
    if ticket is not None and ticket.beat == target_beat and ticket.status != 'settled':
        raise BusinessError(409, 'beat_reserved_for_continuation', 'this beat already has a continuation ticket')


def has_open_ticket(db, session_id) -> bool:
    ticket = session_ticket(db, session_id)
    return ticket is not None and ticket.status != 'settled'


def _store_receipt(db, ticket, receipt):
    db.execute(
        'UPDATE continuation_tickets SET board_receipt_id = ?, board_receipt = ? WHERE ticket_id = ?',
        (receipt['board_receipt_id'], json.dumps(receipt), ticket.ticket_id),
    )


def verify_receipt(db, ticket, receipt) -> Ticket:
    if (
        receipt['ticket_id'] != ticket.ticket_id
        or receipt['session_id'] != ticket.session_id
        or receipt['beat'] != ticket.beat
    ):
        raise BusinessError(409, 'receipt_mismatch', 'board receipt does not match this ticket, session and beat')
    planned = {voice['touch_id']: voice for voice in ticket.planned_voices}
    actual = receipt['voices']
    if not isinstance(actual, list):
        raise BusinessError(409, 'receipt_mismatch', 'board receipt voices are invalid')
    actual_ids = set()
    for voice in actual:
        if set(voice) != {'touch_id', 'channel', 'bend_cents'}:
            raise BusinessError(409, 'receipt_mismatch', 'board receipt voices are invalid')
        base = planned.get(voice['touch_id'])
        if base is None or base['channel'] != voice['channel'] or base['bend_cents'] != voice['bend_cents']:
            raise BusinessError(409, 'receipt_mismatch', 'board receipt voices disagree with the ticket members')
        actual_ids.add(voice['touch_id'])
    allowed = set(planned)
    if not actual_ids <= allowed:
        raise BusinessError(409, 'receipt_mismatch', 'board receipt contains an unknown touch')
    excluded = allowed - actual_ids
    if excluded - {ticket.touch_id}:
        raise BusinessError(409, 'receipt_mismatch', 'only the designated touch may leave the board frame')
    if ticket.touch_id in actual_ids and excluded:
        raise BusinessError(409, 'receipt_mismatch', 'board receipt members are inconsistent')
    return ticket


def sounding_voice_rows(db, ticket, receipt):
    by_touch = {voice.attack.touch_id: voice for voice in active_voices(db, ticket.session_id)}
    members = []
    for item in receipt['voices']:
        voice = by_touch.get(item['touch_id'])
        if voice is None:
            raise BusinessError(409, 'receipt_mismatch', 'board receipt touch is not active in the session')
        if voice.channel != item['channel']:
            raise BusinessError(409, 'receipt_mismatch', 'board receipt channel disagrees with the session')
        members.append(voice)
    return members


def advance_continuation(db, ticket, board_receipt_id, client):
    session = require_open_session(db, ticket.session_id)
    position = beat_position(db, ticket.session_id)

    if ticket.status == 'settled':
        if ticket.board_receipt_id != board_receipt_id:
            raise PendingAcknowledgement(202, 'continuation_pending',
                                         'replay needs the original board receipt id')
        return replay_result(db, ticket)
    if position.next_beat != ticket.beat:
        raise BusinessError(409, 'next_beat_required', f'next beat is {position.next_beat}')

    if ticket.board_receipt is None or ticket.board_receipt.get('board_receipt_id') != board_receipt_id:
        if client is None:
            raise PendingAcknowledgement(202, 'continuation_pending', 'board evidence has not been registered yet')
        try:
            status, payload = client.get('/board_receipt', ticket_id=ticket.ticket_id)
        except Exception as error:
            raise PendingAcknowledgement(202, 'continuation_pending', 'board is not reachable for verification') from error
        if status == 202:
            # This ticket has not sounded yet; find out whether the submitted id
            # already belongs to another ticket (cross-ticket replay -> 409).
            try:
                resolve_status, resolved = client.get(
                    '/board_resolve_receipt', board_receipt_id=board_receipt_id,
                )
            except Exception:
                resolve_status, resolved = None, None
            if resolve_status == 200 and resolved.get('ticket_id') != ticket.ticket_id:
                raise BusinessError(409, 'receipt_mismatch',
                                    'board receipt belongs to a different continuation ticket')
            # An unknown id or an unreachable board means evidence is still unclear.
            raise PendingAcknowledgement(202, 'continuation_pending',
                                         'board has not produced the first sounding yet')
        if status == 404:
            raise BusinessError(409, 'receipt_mismatch',
                                'board has no receipt for this continuation ticket')
        if status != 200:
            raise BusinessError(status, payload.get('error', {}).get('code', 'board_error'),
                                payload.get('error', {}).get('message', 'board rejected the request'))
        if payload.get('ticket_id') != ticket.ticket_id:
            raise BusinessError(409, 'receipt_mismatch',
                                'board receipt belongs to a different continuation ticket')
        if payload['board_receipt_id'] != board_receipt_id:
            # The board's real receipt uses a different id: the submitted evidence
            # is unclear, so the beat cannot advance yet (202), never with a foreign id.
            raise PendingAcknowledgement(202, 'continuation_pending',
                                         'submitted receipt id does not match the board receipt')
        verify_receipt(db, ticket, payload)
        _store_receipt(db, ticket, payload)
        ticket = get_ticket(db, ticket.ticket_id)
        db.execute(
            "UPDATE continuation_tickets SET status = 'sounding_confirmed' WHERE ticket_id = ? AND status = 'issued'",
            (ticket.ticket_id,),
        )
    elif ticket.board_receipt_id != board_receipt_id:
        raise BusinessError(409, 'receipt_mismatch', 'submitted receipt id does not match the stored board receipt')

    ticket = get_ticket(db, ticket.ticket_id)
    receipt = ticket.board_receipt
    members = sounding_voice_rows(db, ticket, receipt)

    from play.cutover import playback_state

    state = playback_state(db, ticket.session_id)
    designated_active = any(voice.attack.touch_id == ticket.touch_id for voice in active_voices(db, ticket.session_id))
    designated_sounding = any(voice.attack.touch_id == ticket.touch_id for voice in members)
    if designated_active != designated_sounding:
        raise BusinessError(409, 'receipt_mismatch',
                            'board receipt does not agree with the designated touch release state')
    frame = emit_beat(
        db, ticket.session_id, ticket.beat, state.edition_id, members,
        board_receipt_id=receipt['board_receipt_id'],
    )

    release_sequence = None
    request_row = db.execute(
        'SELECT * FROM stage_release_requests WHERE ticket_id = ? ORDER BY rowid LIMIT 1', (ticket.ticket_id,),
    ).fetchone()
    designated_present = any(voice.attack.touch_id == ticket.touch_id for voice in members)
    if request_row is not None and designated_present:
        attack = get_attack(db, ticket.session_id, ticket.touch_id)
        release = record_manual_stop_at(db, attack, ticket.beat)
        release_sequence = release.sequence
        confirmation = {
            'ticket_id': ticket.ticket_id,
            'request_id': request_row['request_id'],
            'board_receipt_id': receipt['board_receipt_id'],
            'stop_side': 'after',
            'release': _release_payload(release),
        }
        db.execute(
            '''UPDATE stage_release_requests
               SET status = 'confirmed', release_sequence = ?, receipt = ?
               WHERE request_id = ? AND ticket_id = ?''',
            (release.sequence, json.dumps(confirmation), request_row['request_id'], ticket.ticket_id),
        )
    elif request_row is not None:
        prior = next(
            (
                item
                for item in read_releases(db, ticket.session_id)
                if item.touch_id == ticket.touch_id and item.beat == ticket.beat and item.reason == 'manual'
            ),
            None,
        )
        if prior is None:
            raise RuntimeError('board-order ticket needs a before-side stop for its release request')
        release_sequence = prior.sequence
        confirmation = {
            'ticket_id': ticket.ticket_id,
            'request_id': request_row['request_id'],
            'board_receipt_id': receipt['board_receipt_id'],
            'stop_side': 'before',
            'release': _release_payload(prior),
        }
        db.execute(
            '''UPDATE stage_release_requests
               SET status = 'confirmed', release_sequence = ?, receipt = ?
               WHERE request_id = ? AND ticket_id = ?''',
            (prior.sequence, json.dumps(confirmation), request_row['request_id'], request_row['ticket_id']),
        )

    db.execute(
        '''UPDATE continuation_tickets
           SET status = 'settled', frame_sequence = ?, release_sequence = ?
           WHERE ticket_id = ?''',
        (frame.sequence, release_sequence, ticket.ticket_id),
    )
    db.execute('UPDATE clocks SET last_beat = ? WHERE session_id = ?', (ticket.beat, ticket.session_id))
    return replay_result(db, get_ticket(db, ticket.ticket_id))


def _release_payload(release):
    from dataclasses import asdict

    return asdict(release)


def replay_result(db, ticket) -> dict:
    from dataclasses import asdict

    from play.channels import read_frames

    frame = next(frame for frame in read_frames(db, ticket.session_id) if frame.sequence == ticket.frame_sequence)
    return {'frame': asdict(frame), 'attacks': [], 'stops': [], 'change': None, 'ticket': ticket}
