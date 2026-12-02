from maps.layout import build_layout
from venue import BusinessError


def validate_passages(document):
    layout = build_layout(document)
    closed = set(layout.closed_passages)
    for (source, command), destination in layout.edges.items():
        if (source, destination) in closed:
            raise BusinessError(400, 'edge_crosses_closure', source=source,
                                destination=destination, command=command)
    return layout


def validate_change_stations(layout, positions, targets):
    missing = sorted(set(positions.data() + targets.data()) - layout.stations)
    if missing:
        raise BusinessError(422, 'change_station_missing', stations=missing)
