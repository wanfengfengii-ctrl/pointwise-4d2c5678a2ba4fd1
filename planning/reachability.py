from collections import deque

from broadcast.positions import advance_positions, both_at_targets
from maps.layout import require_station
from planning.route import build_route_plan
from venue import BusinessError


def find_common_route(layout, route):
    if route.map_id != layout.map_id:
        raise BusinessError(400, 'route_map_mismatch')
    for station in route.start.data() + route.targets.data():
        require_station(layout, station)
    queue = deque([route.start])
    parents = {route.start: None}
    while queue:
        positions = queue.popleft()
        if both_at_targets(positions, route.targets):
            commands = []
            while parents[positions] is not None:
                positions, command = parents[positions]
                commands.append(command)
            commands.reverse()
            return build_route_plan(route, commands)
        for command in layout.command_order:
            following = advance_positions(layout, positions, route.targets, command)
            if following is not None and following not in parents:
                parents[following] = positions, command
                queue.append(following)
    return build_route_plan(route, None)
