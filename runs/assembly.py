from dataclasses import dataclass

from broadcast.positions import GroupPositions
from venue import BusinessError


@dataclass(frozen=True)
class AssemblyStatus:
    positions: GroupPositions
    outstanding: tuple[str, ...]

    @property
    def ready(self):
        return not self.outstanding


def check_assembly(session, snapshot):
    if (snapshot.get('run_id') != session.run_id or snapshot.get('preview_id') != session.preview_id
            or snapshot.get('targets') != session.targets.data()):
        raise BusinessError(502, 'desk_opening_mismatch', run_id=session.run_id)
    try:
        positions = GroupPositions.parse(snapshot.get('positions'), 'positions')
    except BusinessError as exc:
        raise BusinessError(502, 'invalid_desk_positions', run_id=session.run_id) from exc
    outstanding = tuple(group for group, station, target in zip(
        ('甲', '乙'), positions.data(), session.targets.data()) if station != target)
    return AssemblyStatus(positions, outstanding)
