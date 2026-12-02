from dataclasses import dataclass

from maps.edges import destination_for
from venue import BusinessError, identifier


@dataclass(frozen=True)
class GroupPositions:
    alpha: str
    beta: str

    @classmethod
    def parse(cls, value, field):
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise BusinessError(400, 'expected_group_pair', field=field)
        return cls(*(identifier(station, field) for station in value))

    def data(self):
        return [self.alpha, self.beta]


def both_at_targets(positions, targets):
    return positions == targets


def advance_positions(layout, positions, targets, command):
    next_stations = []
    for station, target in zip(positions.data(), targets.data()):
        destination = station if station == target else destination_for(layout.edges, station, command)
        if destination is None:
            return None
        next_stations.append(destination)
    return GroupPositions(*next_stations)


def reaches_targets(layout, positions, targets, commands):
    for command in commands:
        if both_at_targets(positions, targets):
            return False
        positions = advance_positions(layout, positions, targets, command)
        if positions is None:
            return False
    return both_at_targets(positions, targets)
