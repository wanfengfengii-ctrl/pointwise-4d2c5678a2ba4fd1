from dataclasses import dataclass

from venue import BusinessError, fields, identifier


@dataclass(frozen=True)
class CommandEdge:
    source: str
    command: str
    destination: str

    def data(self):
        return {'source': self.source, 'command': self.command, 'destination': self.destination}


def index_edges(stations, raw_edges):
    if not isinstance(raw_edges, list):
        raise BusinessError(400, 'invalid_edges')
    index = {}
    for raw in raw_edges:
        fields(raw, ('source', 'command', 'destination'))
        source = identifier(raw['source'], 'source')
        command = identifier(raw['command'], 'command')
        destination = identifier(raw['destination'], 'destination')
        for endpoint in (source, destination):
            if endpoint not in stations:
                raise BusinessError(400, 'unknown_station', station=endpoint)
        key = source, command
        if key in index and index[key] != destination:
            raise BusinessError(400, 'ambiguous_command', station=source, command=command)
        index[key] = destination
    return index


def destination_for(index, station, command):
    return index.get((station, command))
