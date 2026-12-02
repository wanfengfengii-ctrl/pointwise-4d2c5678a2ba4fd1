from dataclasses import dataclass

from broadcast.positions import GroupPositions, advance_positions
from maps.revisions import read_revision
from venue import BusinessError, identifier


@dataclass(frozen=True)
class PlaybackProvenance:
    map_id: str
    command: str
    before: GroupPositions
    after: GroupPositions

    def data(self):
        return {'map_id': self.map_id, 'command': self.command,
                'before': self.before.data(), 'after': self.after.data()}


def verify_event_provenance(db, event, positions, targets):
    try:
        map_id = identifier(event.get('map_id'), 'map_id')
        command = identifier(event.get('command'), 'command')
        before = GroupPositions.parse(event.get('before'), 'before')
        after = GroupPositions.parse(event.get('after'), 'after')
        layout = read_revision(db, map_id)
    except BusinessError as exc:
        raise BusinessError(502, 'invalid_playback_source', sequence=event.get('sequence')) from exc
    known_stations = all(station in layout.stations for station in before.data() + targets.data())
    following = advance_positions(layout, before, targets, command) if known_stations else None
    if before != positions or following != after:
        raise BusinessError(502, 'invalid_playback_move', sequence=event.get('sequence'))
    return PlaybackProvenance(map_id, command, before, after)


def verify_first_passage(event, positions):
    try:
        map_id = identifier(event.get('map_id'), 'map_id')
        command = identifier(event.get('command'), 'command')
        before = GroupPositions.parse(event.get('before'), 'before')
        after = GroupPositions.parse(event.get('after'), 'after')
        passages = event.get('passages')
    except BusinessError as exc:
        raise BusinessError(502, 'invalid_playback_source', sequence=event.get('sequence')) from exc
    if before != positions or after != positions or not isinstance(passages, dict):
        raise BusinessError(502, 'invalid_playback_move', sequence=event.get('sequence'))
    for grp, pair in passages.items():
        index = ('甲', '乙').index(grp) if grp in ('甲', '乙') else -1
        if index < 0 or not isinstance(pair, list) or len(pair) != 2 or pair[0] != positions.data()[index]:
            raise BusinessError(502, 'invalid_playback_passages', sequence=event.get('sequence'))
    return PlaybackProvenance(map_id, command, before, after)
