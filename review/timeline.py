from dataclasses import dataclass

from broadcast.positions import GroupPositions, both_at_targets
from review.provenance import verify_event_provenance
from venue import BusinessError


@dataclass(frozen=True)
class ReviewTimeline:
    start: GroupPositions
    finish: GroupPositions
    events: tuple[dict, ...]


def build_review_timeline(db, session, snapshot, finish):
    events = snapshot.get('events')
    tail = snapshot.get('sequence')
    if not isinstance(events, list) or type(tail) is not int or tail != len(events):
        raise BusinessError(502, 'incomplete_playback_prefix', run_id=session.run_id)
    positions = session.start
    verified = []
    seen_ids = set()
    previous_generation, previous_map = 1, session.initial_map_id
    for seq, event in enumerate(events, 1):
        if (not isinstance(event, dict) or event.get('run_id') != session.run_id
                or type(event.get('sequence')) is not int or event['sequence'] != seq
                or both_at_targets(positions, session.targets)):
            raise BusinessError(502, 'invalid_playback_sequence', sequence=seq)
        request_id, generation = event.get('request_id'), event.get('generation')
        if (not isinstance(request_id, str) or not request_id or request_id in seen_ids
                or type(generation) is not int or generation < previous_generation
                or (generation == previous_generation and event.get('map_id') != previous_map)):
            raise BusinessError(502, 'invalid_playback_identity', sequence=seq)
        provenance = verify_event_provenance(db, event, positions, session.targets)
        positions = provenance.after
        seen_ids.add(request_id)
        previous_generation, previous_map = generation, provenance.map_id
        verified.append({'run_id': session.run_id, 'request_id': request_id, 'sequence': seq,
                         'generation': generation, **provenance.data()})
    if positions != finish or not both_at_targets(positions, session.targets):
        raise BusinessError(502, 'playback_finish_mismatch', run_id=session.run_id)
    return ReviewTimeline(session.start, finish, tuple(verified))
