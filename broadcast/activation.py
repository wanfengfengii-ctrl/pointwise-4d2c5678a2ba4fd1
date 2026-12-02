import json
from dataclasses import dataclass

from broadcast.positions import GroupPositions, reaches_targets
from broadcast.receipts import ActivationReceipt, read_activation_receipt, save_activation_receipt
from maps.closures import validate_change_stations, validate_passages
from maps.layout import Layout, build_layout
from planning.reachability import find_common_route
from planning.route import NoCommonRoute, RouteInput, read_commands
from venue import BusinessError, fields, identifier, packed, transaction


@dataclass(frozen=True)
class ActiveRoute:
    run_id: str
    opening: dict
    layout: Layout
    positions: GroupPositions
    targets: GroupPositions
    sequence: int
    generation: int
    commands: tuple[str, ...]

    def boundary(self):
        return {'positions': self.positions.data(), 'sequence': self.sequence,
                'generation': self.generation}

    def progress(self):
        return {**self.boundary(), 'run_id': self.run_id, 'map_id': self.layout.map_id,
                'targets': self.targets.data()}


def initialize_activation_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS active_routes (
        run_id TEXT PRIMARY KEY,
        opening TEXT NOT NULL,
        layout TEXT NOT NULL,
        positions TEXT NOT NULL,
        sequence INTEGER NOT NULL CHECK(sequence >= 0),
        generation INTEGER NOT NULL CHECK(generation >= 1),
        commands TEXT NOT NULL
    )''')


def read_active_route(db, run_id):
    row = db.execute('SELECT * FROM active_routes WHERE run_id = ?', (run_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'run_not_found', run_id=run_id)
    opening = json.loads(row['opening'])
    return ActiveRoute(run_id, opening, build_layout(json.loads(row['layout'])),
                       GroupPositions.parse(json.loads(row['positions']), 'positions'),
                       GroupPositions.parse(opening['targets'], 'targets'),
                       row['sequence'], row['generation'], tuple(json.loads(row['commands'])))


def activate_opening(db, message):
    fields(message, ('run_id', 'preview_id', 'map_id', 'map', 'start', 'targets', 'commands'),
           ('split_first', 'policy'))
    run_id = identifier(message['run_id'], 'run_id')
    preview_id = identifier(message['preview_id'], 'preview_id')
    split_first = message.get('split_first', False)
    if type(split_first) is not bool:
        raise BusinessError(400, 'invalid_fields', unexpected=['split_first'])
    policy = message.get('policy', 'on_broadcast')
    if policy not in ('on_broadcast', 'per_group'):
        raise BusinessError(400, 'invalid_fields', unexpected=['policy'])
    layout = validate_passages(message['map'])
    route = RouteInput.parse({name: message[name] for name in ('map_id', 'start', 'targets')})
    commands = read_commands(message['commands'])
    if layout.map_id != route.map_id:
        raise BusinessError(400, 'route_map_mismatch')
    if any(station not in layout.stations for station in route.start.data() + route.targets.data()):
        raise BusinessError(400, 'invalid_opening_stations')
    if not reaches_targets(layout, route.start, route.targets, commands):
        raise BusinessError(422, 'invalid_opening_route')
    evidence = {'run_id': run_id, 'preview_id': preview_id, **route.data(), 'commands': list(commands)}
    opening = packed({**evidence, 'map': layout.data()})
    with transaction(db):
        existing = db.execute('SELECT opening FROM active_routes WHERE run_id = ?', (run_id,)).fetchone()
        if existing is not None:
            if existing['opening'] != opening:
                raise BusinessError(409, 'run_conflict', run_id=run_id)
        else:
            db.execute('INSERT INTO active_routes VALUES (?, ?, ?, ?, 0, 1, ?)',
                       (run_id, opening, packed(layout.data()), packed(route.start.data()), packed(commands)))
            if split_first:
                from broadcast.passages import GROUPS, _install_split_opening, opening_passages
                for grp, station, target in zip(GROUPS, route.start.data(), route.targets.data()):
                    if station == target:
                        raise BusinessError(409, 'split_first_ineligible', group=grp)
                passages = opening_passages(layout, route.start, commands[0])
                _install_split_opening(db, run_id, policy, passages, commands)
    return evidence


def activate_change(db, message):
    fields(message, ('request_id', 'run_id', 'map', 'basis', 'commands'))
    request_id = identifier(message['request_id'], 'request_id')
    run_id = identifier(message['run_id'], 'run_id')
    layout = validate_passages(message['map'])
    proposed = None if message['commands'] is None else read_commands(message['commands'])
    with transaction(db):
        original = read_activation_receipt(db, request_id, run_id=run_id, map_id=layout.map_id)
        if original is not None:
            return original
        active = read_active_route(db, run_id)
        commands = None
        error = None
        try:
            validate_change_stations(layout, active.positions, active.targets)
            if (message['basis'] == active.boundary() and proposed is not None
                    and reaches_targets(layout, active.positions, active.targets, proposed)):
                commands = proposed
            else:
                route = RouteInput(layout.map_id, active.positions, active.targets)
                commands = find_common_route(layout, route).commands
        except NoCommonRoute:
            error = 'no_common_route'
        except BusinessError as exc:
            if exc.body['error'] != 'change_station_missing':
                raise
            error = exc.body['error']
        generation = active.generation
        if commands is not None:
            generation += 1
            db.execute('UPDATE active_routes SET layout = ?, generation = ?, commands = ? WHERE run_id = ?',
                       (packed(layout.data()), generation, packed(commands), run_id))
        receipt = ActivationReceipt(request_id, run_id, layout.map_id,
                                    'activated' if commands is not None else 'rejected',
                                    active.positions.data(), active.sequence, generation,
                                    None if commands is None else list(commands), error)
        save_activation_receipt(db, receipt)
        return receipt
