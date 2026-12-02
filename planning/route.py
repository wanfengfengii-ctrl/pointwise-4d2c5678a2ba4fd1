from dataclasses import dataclass

from broadcast.positions import GroupPositions
from venue import BusinessError, fields, identifier


class NoCommonRoute(Exception):
    pass


@dataclass(frozen=True)
class RouteInput:
    map_id: str
    start: GroupPositions
    targets: GroupPositions

    @classmethod
    def parse(cls, value):
        fields(value, ('map_id', 'start', 'targets'))
        return cls(identifier(value['map_id'], 'map_id'),
                   GroupPositions.parse(value['start'], 'start'),
                   GroupPositions.parse(value['targets'], 'targets'))

    def data(self):
        return {'map_id': self.map_id, 'start': self.start.data(), 'targets': self.targets.data()}


@dataclass(frozen=True)
class RoutePlan:
    route: RouteInput
    commands: tuple[str, ...]

    def data(self):
        return {**self.route.data(), 'commands': list(self.commands)}


def read_commands(value):
    if not isinstance(value, (tuple, list)):
        raise BusinessError(400, 'invalid_commands')
    return tuple(identifier(command, 'command') for command in value)


def build_route_plan(route, commands):
    if commands is None:
        raise NoCommonRoute(route.map_id)
    return RoutePlan(route, read_commands(commands))
