from dataclasses import dataclass

from broadcast.activation import read_active_route
from broadcast.journal import PlaybackEvent, append_playback
from broadcast.positions import advance_positions, both_at_targets
from broadcast.receipts import PlaybackReceipt, read_playback_receipt, save_playback_receipt
from venue import BusinessError, fields, identifier, packed, transaction


@dataclass(frozen=True)
class CueCredential:
    run_id: str
    generation: int
    sequence: int
    command: str

    @classmethod
    def parse(cls, value):
        fields(value, ('run_id', 'generation', 'sequence', 'command'))
        for name in ('sequence', 'generation'):
            if type(value[name]) is not int or value[name] < 1:
                raise BusinessError(400, 'invalid_cue', field=name)
        return cls(identifier(value['run_id'], 'run_id'), value['generation'], value['sequence'],
                   identifier(value['command'], 'command'))

    def data(self):
        return dict(vars(self))


def current_cue(active):
    if not active.commands:
        return None
    return CueCredential(active.run_id, active.generation, active.sequence + 1, active.commands[0])


def issue_next_cue(db, run_id):
    active = read_active_route(db, run_id)
    cue = current_cue(active)
    return {**active.progress(), 'cue': None if cue is None else cue.data()}


def play_broadcast(db, run_id, request_id, credential):
    params = credential.data()
    with transaction(db):
        original = read_playback_receipt(db, request_id, run_id, params)
        if original is not None:
            return original
        active = read_active_route(db, run_id)
        event = None
        if credential == current_cue(active):
            following = advance_positions(active.layout, active.positions, active.targets, credential.command)
            remaining = active.commands[1:]
            if following is None or both_at_targets(following, active.targets) != (not remaining):
                raise BusinessError(500, 'inconsistent_active_route', run_id=run_id)
            event = PlaybackEvent(run_id, request_id, credential.sequence, active.generation,
                                  active.layout.map_id, credential.command, active.positions, following)
            db.execute('UPDATE active_routes SET positions = ?, sequence = ?, commands = ? WHERE run_id = ?',
                       (packed(following.data()), credential.sequence, packed(remaining), run_id))
            append_playback(db, event)
        receipt = PlaybackReceipt(request_id, run_id, params, None if event is None else event.data())
        save_playback_receipt(db, receipt)
        return receipt
