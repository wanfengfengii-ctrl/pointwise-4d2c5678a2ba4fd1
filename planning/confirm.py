from dataclasses import dataclass

from broadcast.positions import GroupPositions, reaches_targets
from planning.route import read_commands
from venue import BusinessError


@dataclass(frozen=True)
class ActivationEvidence:
    request_id: str
    run_id: str
    map_id: str
    status: str
    positions: GroupPositions
    sequence: int
    generation: int
    commands: tuple[str, ...] | None
    error: str | None

    def data(self):
        return {**vars(self), 'positions': self.positions.data(),
                'commands': None if self.commands is None else list(self.commands)}


def assess_activation_evidence(request, evidence, layout, targets):
    if not isinstance(evidence, dict):
        return None
    if tuple(evidence.get(field) for field in ('request_id', 'run_id', 'map_id')) != (
            request.request_id, request.run_id, request.map_id):
        return None
    seq, generation = evidence.get('sequence'), evidence.get('generation')
    if type(seq) is not int or seq < 0 or type(generation) is not int or generation < 1:
        return None
    if not {'commands', 'error'}.issubset(evidence):
        return None
    try:
        positions = GroupPositions.parse(evidence.get('positions'), 'positions')
        commands = None if evidence['commands'] is None else read_commands(evidence['commands'])
    except BusinessError:
        return None
    status, error = evidence.get('status'), evidence['error']
    missing_station = any(station not in layout.stations for station in positions.data() + targets.data())
    if status == 'activated':
        if generation < 2 or error is not None or commands is None or missing_station:
            return None
        if not reaches_targets(layout, positions, targets, commands):
            return None
    elif status == 'rejected':
        valid_error = 'change_station_missing' if missing_station else 'no_common_route'
        if commands is not None or error != valid_error:
            return None
    else:
        return None
    return ActivationEvidence(request.request_id, request.run_id, request.map_id, status,
                              positions, seq, generation, commands, error)
