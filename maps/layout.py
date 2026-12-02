from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from maps.edges import CommandEdge, index_edges
from venue import BusinessError, fields, identifier


@dataclass(frozen=True)
class Layout:
    map_id: str
    stations: frozenset[str]
    command_order: tuple[str, ...]
    edges: Mapping[tuple[str, str], str]
    closed_passages: tuple[tuple[str, str], ...]

    def data(self):
        return {
            'map_id': self.map_id,
            'stations': sorted(self.stations),
            'command_order': list(self.command_order),
            'edges': [CommandEdge(source, command, dest).data()
                      for (source, command), dest in sorted(self.edges.items())],
            'closed_passages': [list(pair) for pair in self.closed_passages],
        }


def build_layout(document):
    fields(document, ('map_id', 'stations', 'edges'), ('command_order', 'closed_passages'))
    map_id = identifier(document['map_id'], 'map_id')
    raw_stations = document['stations']
    if not isinstance(raw_stations, list) or not raw_stations:
        raise BusinessError(400, 'invalid_stations')
    stations = frozenset(identifier(station, 'station') for station in raw_stations)
    if len(stations) != len(raw_stations):
        raise BusinessError(400, 'duplicate_station')
    index = index_edges(stations, document['edges'])
    used = dict.fromkeys(command for _, command in index)
    order = document.get('command_order', list(used))
    if not isinstance(order, list):
        raise BusinessError(400, 'invalid_command_order')
    commands = tuple(identifier(command, 'command_order') for command in order)
    if len(set(commands)) != len(commands) or not set(used).issubset(commands):
        raise BusinessError(400, 'invalid_command_order')
    raw_closed = document.get('closed_passages', [])
    if not isinstance(raw_closed, list):
        raise BusinessError(400, 'invalid_closed_passages')
    closed = set()
    for pair in raw_closed:
        if not isinstance(pair, list) or len(pair) != 2:
            raise BusinessError(400, 'invalid_closed_passage')
        source, destination = (identifier(station, 'closed_passage') for station in pair)
        for station in (source, destination):
            if station not in stations:
                raise BusinessError(400, 'unknown_station', station=station)
        closed.add((source, destination))
    return Layout(map_id, stations, commands, MappingProxyType(index), tuple(sorted(closed)))


def require_station(layout, station):
    if station not in layout.stations:
        raise BusinessError(400, 'unknown_station', station=station, map_id=layout.map_id)
    return station
