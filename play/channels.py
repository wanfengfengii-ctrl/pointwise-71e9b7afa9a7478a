import json
from dataclasses import asdict, dataclass

from clock.inputs import record_input
from score.bends import bend_at


CHANNELS = (1, 2)


@dataclass(frozen=True)
class PlaybackFrame:
    sequence: int
    session_id: int
    beat: int
    edition_id: int
    channels: dict[str, int]
    voices: list[dict]
    board_receipt_id: int | None = None


def emit_beat(db, session_id, beat, edition_id, voices, board_receipt_id=None) -> PlaybackFrame:
    channels = {}
    for voice in voices:
        key = str(voice.channel)
        desired = bend_at(voice.note, beat)
        if key in channels and channels[key] != desired:
            raise RuntimeError(f'incompatible channel assignment at beat {beat}')
        channels[key] = desired

    sounding = []
    for voice in voices:
        attack = voice.attack
        sounding.append({
            'touch_id': attack.touch_id,
            'note_id': attack.note_id,
            'edition_id': attack.edition_id,
            'channel': voice.channel,
            'bend_cents': channels[str(voice.channel)],
        })
    entry = record_input(db, session_id, beat, 'frame')
    frame = PlaybackFrame(entry.sequence, session_id, beat, edition_id, channels, sounding, board_receipt_id)
    db.execute('INSERT INTO frames (sequence, payload) VALUES (?, ?)', (entry.sequence, json.dumps(asdict(frame))))
    return frame


def read_frames(db, session_id):
    rows = db.execute(
        'SELECT payload FROM beat_inputs JOIN frames USING (sequence) WHERE session_id = ? ORDER BY sequence',
        (session_id,),
    )
    frames = []
    for row in rows:
        payload = json.loads(row['payload'])
        payload.setdefault('board_receipt_id', None)
        frames.append(PlaybackFrame(**payload))
    return frames
