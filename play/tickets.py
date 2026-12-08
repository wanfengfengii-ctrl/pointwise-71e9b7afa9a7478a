"""Shared continuation-ticket shapes used by both the desk and the sound board."""

from play.channels import CHANNELS
from score.bends import bend_at

# The service publishes exactly one release policy. Both policy engines are
# implemented on the board, but every newly issued ticket carries this one.
PUBLISHED_POLICY = 'guaranteed'
POLICIES = ('guaranteed', 'board_order')


def planned_voice(voice, beat):
    """Project an active desk voice onto the board's voice shape."""
    return {
        'touch_id': voice.attack.touch_id,
        'channel': voice.channel,
        'bend_cents': bend_at(voice.note, beat),
    }


def planned_voices(voices, beat):
    return [planned_voice(voice, beat) for voice in voices]


def normalize_voices(voices):
    return sorted(
        (
            {
                'touch_id': int(item['touch_id']),
                'channel': int(item['channel']),
                'bend_cents': int(item['bend_cents']),
            }
            for item in voices
        ),
        key=lambda item: item['touch_id'],
    )


def validate_voice(item):
    if not isinstance(item, dict) or set(item) != {'touch_id', 'channel', 'bend_cents'}:
        raise ValueError('each voice needs touch_id, channel and bend_cents')
    if type(item['touch_id']) is not int or item['touch_id'] < 1:
        raise ValueError('voice touch_id must be a positive integer')
    if item['channel'] not in CHANNELS:
        raise ValueError('voice channel must be 1 or 2')
    if type(item['bend_cents']) is not int:
        raise ValueError('voice bend_cents must be an integer')
    return item


def validate_voice_list(voices):
    if not isinstance(voices, list) or not voices:
        raise ValueError('a ticket needs a nonempty planned voices list')
    seen = set()
    for item in voices:
        validate_voice(item)
        if item['touch_id'] in seen:
            raise ValueError('duplicate touch_id in ticket voices')
        seen.add(item['touch_id'])
    return voices
