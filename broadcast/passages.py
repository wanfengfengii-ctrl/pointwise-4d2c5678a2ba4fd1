"""首令分组实到：分组首播、准行、实到与计划封道的台端办理。"""
import json
from dataclasses import dataclass

from broadcast.activation import read_active_route
from broadcast.journal import PlaybackEvent
from broadcast.positions import GroupPositions
from broadcast.receipts import save_playback_receipt
from maps.closures import validate_change_stations, validate_passages
from maps.edges import destination_for
from planning.reachability import find_common_route
from planning.route import NoCommonRoute, RouteInput
from venue import BusinessError, fields, identifier, packed, transaction

GROUPS = ('甲', '乙')
POLICIES = ('on_broadcast', 'per_group')
STATUSES = ('unplayed', 'unpermitted', 'permitted', 'arrived', 'cancelled')


def initialize_passage_schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS passage_runs (
            run_id TEXT PRIMARY KEY REFERENCES active_routes(run_id),
            policy TEXT NOT NULL CHECK(policy IN ('on_broadcast', 'per_group')),
            first_broadcast_id TEXT,
            first_map_id TEXT,
            first_command TEXT,
            tail_commands TEXT NOT NULL,
            settled INTEGER NOT NULL CHECK(settled IN (0, 1))
        );
        CREATE TABLE IF NOT EXISTS passage_groups (
            run_id TEXT NOT NULL REFERENCES passage_runs(run_id),
            grp TEXT NOT NULL CHECK(grp IN ('甲', '乙')),
            passage TEXT NOT NULL,
            permit_id TEXT,
            arrival_station TEXT,
            status TEXT NOT NULL,
            cancelled_by TEXT,
            PRIMARY KEY(run_id, grp)
        );
        CREATE TABLE IF NOT EXISTS passage_permits (
            permit_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            first_broadcast_id TEXT NOT NULL,
            grp TEXT NOT NULL,
            map_id TEXT NOT NULL,
            passage TEXT NOT NULL,
            UNIQUE(run_id, grp)
        );
        CREATE TABLE IF NOT EXISTS passage_permit_claims (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            grp TEXT NOT NULL,
            permit_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS passage_arrivals (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            first_broadcast_id TEXT NOT NULL,
            grp TEXT NOT NULL,
            permit_id TEXT NOT NULL,
            station TEXT NOT NULL,
            UNIQUE(run_id, grp)
        );
        CREATE TABLE IF NOT EXISTS passage_closures (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            map_id TEXT NOT NULL,
            layout TEXT NOT NULL,
            closed_passages TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'activated', 'rejected')),
            error TEXT,
            tail_commands TEXT
        );
    ''')


def _group(value):
    value = identifier(value, 'group')
    if value not in GROUPS:
        raise BusinessError(400, 'invalid_group', group=value)
    return value


def read_passage_run(db, run_id, *, required=True):
    row = db.execute('SELECT * FROM passage_runs WHERE run_id = ?', (run_id,)).fetchone()
    if row is None:
        if required:
            raise BusinessError(409, 'split_first_disabled', run_id=run_id)
        return None
    return row


def ensure_split_run(db, run_id):
    row = read_passage_run(db, run_id)
    if row is None:
        raise BusinessError(409, 'split_first_disabled', run_id=run_id)
    return row


def opening_passages(layout, start, command):
    passages = {}
    for grp, station in zip(GROUPS, start.data()):
        destination = destination_for(layout.edges, station, command)
        if destination is None:
            raise BusinessError(422, 'invalid_opening_route')
        passages[grp] = [station, destination]
    return passages


def _install_split_opening(db, run_id, policy, passages, commands):
    if db.execute('SELECT 1 FROM passage_runs WHERE run_id = ?', (run_id,)).fetchone() is None:
        db.execute('INSERT INTO passage_runs (run_id, policy, tail_commands, settled) VALUES (?, ?, ?, 0)',
                   (run_id, policy, packed(list(commands[1:]))))
        for grp in GROUPS:
            db.execute('INSERT INTO passage_groups (run_id, grp, passage, status) VALUES (?, ?, ?, ?)',
                       (run_id, grp, packed(passages[grp]), 'unplayed'))


def is_split_run(db, run_id):
    return read_passage_run(db, run_id, required=False) is not None


def first_passage_window(db, run_id):
    """首播后至首令结清前返回 True。"""
    row = read_passage_run(db, run_id, required=False)
    return row is not None and row['first_broadcast_id'] is not None and row['settled'] == 0


def _permit_document(row):
    if row is None:
        return None
    return {'permit_id': row['permit_id'], 'run_id': row['run_id'],
            'first_broadcast_id': row['first_broadcast_id'], 'group': row['grp'],
            'map_id': row['map_id'], 'passage': json.loads(row['passage'])}


def _arrival_document(db, run_id, grp):
    row = db.execute('SELECT * FROM passage_arrivals WHERE run_id = ? AND grp = ?',
                     (run_id, grp)).fetchone()
    if row is None:
        return None
    return {'run_id': row['run_id'], 'request_id': row['request_id'],
            'first_broadcast_id': row['first_broadcast_id'], 'group': row['grp'],
            'permit_id': row['permit_id'], 'station': row['station']}


def _read_permit(db, permit_id):
    row = db.execute('SELECT * FROM passage_permits WHERE permit_id = ?', (permit_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'permit_not_found', permit_id=permit_id)
    return row


def _pending_closure(db, run_id):
    return db.execute('SELECT * FROM passage_closures WHERE run_id = ? AND status = ?',
                      (run_id, 'pending')).fetchone()


def _group_rows(db, run_id):
    return {row['grp']: row for row in
            db.execute('SELECT * FROM passage_groups WHERE run_id = ?', (run_id,))}


def _create_permit(db, run_id, first_broadcast_id, grp, map_id, passage, *, created_by):
    permit_id = f'permit-{run_id}-{grp}'
    db.execute('''INSERT INTO passage_permits
                  (permit_id, run_id, first_broadcast_id, grp, map_id, passage)
                  VALUES (?, ?, ?, ?, ?, ?)''',
               (permit_id, run_id, first_broadcast_id, grp, map_id, packed(passage)))
    db.execute("UPDATE passage_groups SET status = 'permitted', permit_id = ? "
               'WHERE run_id = ? AND grp = ?', (permit_id, run_id, grp))
    if created_by is not None:
        db.execute('INSERT INTO passage_permit_claims VALUES (?, ?, ?, ?)',
                   (created_by, run_id, grp, permit_id))
    return _read_permit(db, permit_id)


def play_first_passage(db, active, request_id, credential):
    """分组首播：出声但不推进停点，固定两组原边，按口径准备准行。"""
    run_id = active.run_id
    row = ensure_split_run(db, run_id)
    if row['first_broadcast_id'] is not None:
        return None
    command = credential.command
    passages = opening_passages(active.layout, active.positions, command)
    event = PlaybackEvent(run_id, request_id, credential.sequence, active.generation,
                          active.layout.map_id, command, active.positions, active.positions)
    event_document = {**event.data(), 'passages': passages}
    following_sequence = credential.sequence
    with transaction(db):
        if db.execute('SELECT first_broadcast_id FROM passage_runs WHERE run_id = ?',
                      (run_id,)).fetchone()['first_broadcast_id'] is not None:
            return None
        db.execute('INSERT INTO playback_journal VALUES (?, ?, ?, ?)',
                   (run_id, event.sequence, request_id, packed(event_document)))
        db.execute('UPDATE active_routes SET sequence = ?, commands = ? WHERE run_id = ?',
                   (following_sequence, packed([]), run_id))
        db.execute('''UPDATE passage_runs
                      SET first_broadcast_id = ?, first_map_id = ?, first_command = ?, settled = 0
                      WHERE run_id = ?''',
                   (request_id, active.layout.map_id, command, run_id))
        for grp, passage in passages.items():
            db.execute("UPDATE passage_groups SET passage = ?, status = 'unpermitted' "
                       'WHERE run_id = ? AND grp = ?', (packed(passage), run_id, grp))
        if row['policy'] == 'on_broadcast':
            for grp, passage in passages.items():
                _create_permit(db, run_id, request_id, grp, active.layout.map_id, passage,
                               created_by=None)
        receipt = {'request_id': request_id, 'run_id': run_id,
                   'credential': credential.data(), 'event': event_document}
        save_playback_receipt(db, _ReplayReceipt(request_id, run_id, credential.data(), event_document))
    return receipt


@dataclass(frozen=True)
class _ReplayReceipt:
    request_id: str
    run_id: str
    credential: dict
    event: dict

    def data(self):
        return {'request_id': self.request_id, 'run_id': self.run_id,
                'credential': self.credential, 'event': self.event}


def _restore_tail(db, run_id):
    row = ensure_split_run(db, run_id)
    active = read_active_route(db, run_id)
    commands = json.loads(row['tail_commands'])
    db.execute('UPDATE active_routes SET commands = ? WHERE run_id = ?',
               (packed(commands), run_id))
    db.execute('UPDATE passage_runs SET settled = 1 WHERE run_id = ?', (run_id,))
    return active


def _settle_if_complete(db, run_id):
    row = ensure_split_run(db, run_id)
    if row['settled'] == 1 or _pending_closure(db, run_id) is not None:
        return
    groups = _group_rows(db, run_id)
    if all(groups[grp]['status'] == 'arrived' for grp in GROUPS):
        _restore_tail(db, run_id)


def issue_permit(db, body):
    fields(body, ('run_id', 'request_id', 'first_broadcast_id', 'group'))
    run_id = identifier(body['run_id'], 'run_id')
    request_id = identifier(body['request_id'], 'request_id')
    first_broadcast_id = identifier(body['first_broadcast_id'], 'first_broadcast_id')
    grp = _group(body['group'])
    with transaction(db):
        run = ensure_split_run(db, run_id)
        if run['first_broadcast_id'] is None:
            raise BusinessError(409, 'first_broadcast_not_played', run_id=run_id)
        if run['first_broadcast_id'] != first_broadcast_id:
            raise BusinessError(409, 'first_broadcast_mismatch', run_id=run_id)
        claim = db.execute('SELECT * FROM passage_permit_claims WHERE request_id = ?',
                           (request_id,)).fetchone()
        if claim is not None and (claim['run_id'], claim['grp']) != (run_id, grp):
            raise BusinessError(409, 'request_conflict', request_id=request_id)
        group = _group_rows(db, run_id)[grp]
        if group['status'] == 'cancelled':
            raise BusinessError(409, 'group_cancelled', group=grp)
        closure = _pending_closure(db, run_id)
        if closure is not None and group['permit_id'] is None:
            closed = {tuple(pair) for pair in json.loads(closure['closed_passages'])}
            if tuple(json.loads(group['passage'])) in closed:
                raise BusinessError(409, 'passage_closure_pending', group=grp)
        existing = None
        if group['permit_id'] is not None:
            existing = _read_permit(db, group['permit_id'])
        if group['status'] in ('permitted', 'arrived'):
            if claim is None:
                db.execute('INSERT INTO passage_permit_claims VALUES (?, ?, ?, ?)',
                           (request_id, run_id, grp, existing['permit_id']))
            return _permit_document(existing)
        permit = _create_permit(db, run_id, first_broadcast_id, grp, run['first_map_id'],
                                json.loads(group['passage']), created_by=request_id)
        return _permit_document(permit)


def _prospective_positions(groups):
    positions = []
    for grp in GROUPS:
        group = groups[grp]
        if group['arrival_station'] is not None:
            positions.append(group['arrival_station'])
        elif group['permit_id'] is not None or group['status'] == 'arrived':
            positions.append(json.loads(group['passage'])[1])
        else:
            positions.append(json.loads(group['passage'])[0])
    return GroupPositions(*positions)


def _check_closure_feasibility(layout, groups, targets):
    """在启用点的有据停点上核对站点与共同尾路，返回 (error, plan)。"""
    positions = _prospective_positions(groups)
    try:
        validate_change_stations(layout, positions, targets)
        plan = find_common_route(layout, RouteInput(layout.map_id, positions, targets))
    except NoCommonRoute:
        return 'no_common_route', None
    except BusinessError as exc:
        if exc.body['error'] != 'change_station_missing':
            raise
        return 'change_station_missing', None
    return None, plan


def _activation_ready(groups, closed):
    for grp in GROUPS:
        group = groups[grp]
        if group['status'] == 'cancelled':
            raise BusinessError(500, 'inconsistent_passage_state')
        if group['status'] != 'arrived':
            if group['permit_id'] is not None:
                return False
            if tuple(json.loads(group['passage'])) not in closed:
                return False
    return True


def _evaluate_closure(db, run_id, closure):
    groups = _group_rows(db, run_id)
    closed = {tuple(pair) for pair in json.loads(closure['closed_passages'])}
    active = read_active_route(db, run_id)
    layout = validate_passages(json.loads(closure['layout']))
    ready = _activation_ready(groups, closed)
    if not ready:
        return 'pending', None, None
    # 启用条件齐备后，在启用点的有据停点核对站点与共同尾路；无尾路拒绝并恢复旧腿资格
    error, plan = _check_closure_feasibility(layout, groups, active.targets)
    if error is not None:
        db.execute('UPDATE passage_closures SET status = ?, error = ? WHERE request_id = ?',
                   ('rejected', error, closure['request_id']))
        return 'rejected', _closure_receipt(db, closure['request_id'], layout,
                                            active.generation, None, error), error
    positions = _prospective_positions(groups)
    generation = active.generation + 1
    db.execute('UPDATE active_routes SET layout = ?, generation = ?, commands = ?, positions = ? '
               'WHERE run_id = ?',
               (packed(layout.data()), generation, packed(list(plan.commands)),
                packed(positions.data()), run_id))
    for grp in GROUPS:
        if groups[grp]['status'] in ('unpermitted', 'unplayed'):
            db.execute("UPDATE passage_groups SET status = 'cancelled', cancelled_by = ? "
                       'WHERE run_id = ? AND grp = ?', (closure['request_id'], run_id, grp))
    db.execute("UPDATE passage_closures SET status = 'activated', tail_commands = ? "
               'WHERE request_id = ?', (packed(list(plan.commands)), closure['request_id']))
    db.execute('UPDATE passage_runs SET settled = 1 WHERE run_id = ?', (run_id,))
    receipt = _closure_receipt(db, closure['request_id'], layout, generation, list(plan.commands), None)
    return 'activated', receipt, None


def _closure_receipt(db, request_id, layout, generation, commands, error):
    closure = db.execute('SELECT * FROM passage_closures WHERE request_id = ?',
                         (request_id,)).fetchone()
    active = read_active_route(db, closure['run_id'])
    return {'request_id': request_id, 'run_id': closure['run_id'], 'map_id': closure['map_id'],
            'status': closure['status'], 'positions': active.positions.data(),
            'sequence': active.sequence, 'generation': active.generation,
            'commands': commands if closure['status'] == 'activated' else None,
            'closed_passages': json.loads(closure['closed_passages']), 'error': error}


def submit_passage_closure(db, message):
    fields(message, ('request_id', 'run_id', 'map'))
    request_id = identifier(message['request_id'], 'request_id')
    run_id = identifier(message['run_id'], 'run_id')
    layout = validate_passages(message['map'])
    with transaction(db):
        existing = db.execute('SELECT * FROM passage_closures WHERE request_id = ?',
                              (request_id,)).fetchone()
        if existing is not None:
            if (existing['run_id'], existing['map_id']) != (run_id, layout.map_id):
                raise BusinessError(409, 'request_conflict', request_id=request_id)
            return read_passage_closure(db, request_id)
        run = ensure_split_run(db, run_id)
        if run['first_broadcast_id'] is None or run['settled'] == 1:
            raise BusinessError(409, 'passage_window_closed', run_id=run_id)
        if db.execute("SELECT 1 FROM passage_closures WHERE run_id = ? AND status != 'rejected'",
                      (run_id,)).fetchone() is not None:
            raise BusinessError(409, 'closure_already_requested', run_id=run_id)
        originals = {tuple(json.loads(row['passage']))
                     for row in db.execute('SELECT passage FROM passage_groups WHERE run_id = ?', (run_id,))}
        if not (originals & set(layout.closed_passages)):
            raise BusinessError(409, 'closure_missed_passage', run_id=run_id)
        db.execute('INSERT INTO passage_closures VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                   (request_id, run_id, layout.map_id, packed(layout.data()),
                    packed([list(pair) for pair in layout.closed_passages]), 'pending', None, None))
        closure = db.execute('SELECT * FROM passage_closures WHERE request_id = ?',
                             (request_id,)).fetchone()
        status, receipt, _ = _evaluate_closure(db, run_id, closure)
        if status == 'pending':
            active = read_active_route(db, run_id)
            return {'request_id': request_id, 'run_id': run_id, 'map_id': layout.map_id,
                    'status': 'pending', 'positions': active.positions.data(),
                    'sequence': active.sequence, 'generation': active.generation,
                    'commands': None, 'closed_passages': [list(pair) for pair in layout.closed_passages],
                    'error': None}
        if status == 'rejected':
            return receipt
        return receipt


def read_passage_closure(db, request_id):
    identifier(request_id, 'request_id')
    closure = db.execute('SELECT * FROM passage_closures WHERE request_id = ?',
                         (request_id,)).fetchone()
    if closure is None:
        raise BusinessError(404, 'closure_not_found', request_id=request_id)
    if closure['status'] == 'pending':
        with transaction(db):
            fresh = db.execute('SELECT * FROM passage_closures WHERE request_id = ?',
                               (request_id,)).fetchone()
            if fresh['status'] == 'pending':
                status, receipt, _ = _evaluate_closure(db, closure['run_id'], fresh)
                if status == 'pending':
                    active = read_active_route(db, closure['run_id'])
                    return {'request_id': request_id, 'run_id': closure['run_id'],
                            'map_id': closure['map_id'], 'status': 'pending',
                            'positions': active.positions.data(), 'sequence': active.sequence,
                            'generation': active.generation, 'commands': None,
                            'closed_passages': json.loads(closure['closed_passages']), 'error': None}
                return receipt
            return read_passage_closure(db, request_id)
    active = read_active_route(db, closure['run_id'])
    commands = None
    if closure['status'] == 'activated':
        commands = list(active.commands)
    return {'request_id': request_id, 'run_id': closure['run_id'], 'map_id': closure['map_id'],
            'status': closure['status'], 'positions': active.positions.data(),
            'sequence': active.sequence, 'generation': active.generation, 'commands': commands,
            'closed_passages': json.loads(closure['closed_passages']), 'error': closure['error']}


def record_arrival(db, body):
    names = ('run_id', 'request_id', 'first_broadcast_id', 'group', 'permit_id', 'station')
    fields(body, names)
    run_id = identifier(body['run_id'], 'run_id')
    request_id = identifier(body['request_id'], 'request_id')
    first_broadcast_id = identifier(body['first_broadcast_id'], 'first_broadcast_id')
    grp = _group(body['group'])
    permit_id = identifier(body['permit_id'], 'permit_id')
    station = identifier(body['station'], 'station')
    with transaction(db):
        run = ensure_split_run(db, run_id)
        if run['first_broadcast_id'] is None:
            raise BusinessError(409, 'first_broadcast_not_played', run_id=run_id)
        if run['first_broadcast_id'] != first_broadcast_id:
            raise BusinessError(409, 'first_broadcast_mismatch', run_id=run_id)
        original = db.execute('SELECT * FROM passage_arrivals WHERE request_id = ?',
                              (request_id,)).fetchone()
        if original is not None:
            params = (run_id, first_broadcast_id, grp, permit_id, station)
            if tuple(original[name] for name in
                     ('run_id', 'first_broadcast_id', 'grp', 'permit_id', 'station')) != params:
                raise BusinessError(409, 'request_conflict', request_id=request_id)
            return _arrival_document(db, run_id, grp)
        group = _group_rows(db, run_id)[grp]
        if group['status'] == 'arrived':
            raise BusinessError(409, 'group_arrived', group=grp)
        if group['status'] == 'cancelled':
            raise BusinessError(409, 'group_cancelled', group=grp)
        permit = _read_permit(db, permit_id)
        if permit['run_id'] != run_id or permit['grp'] != grp:
            raise BusinessError(409, 'permit_mismatch', permit_id=permit_id)
        if group['permit_id'] != permit_id:
            raise BusinessError(409, 'permit_mismatch', permit_id=permit_id)
        passage = json.loads(permit['passage'])
        if station != passage[1]:
            raise BusinessError(409, 'arrival_station_mismatch', station=station)
        db.execute('INSERT INTO passage_arrivals VALUES (?, ?, ?, ?, ?, ?)',
                   (request_id, run_id, first_broadcast_id, grp, permit_id, station))
        db.execute("UPDATE passage_groups SET status = 'arrived', arrival_station = ? "
                   'WHERE run_id = ? AND grp = ?', (station, run_id, grp))
        active = read_active_route(db, run_id)
        positions = list(active.positions.data())
        positions[GROUPS.index(grp)] = station
        db.execute('UPDATE active_routes SET positions = ? WHERE run_id = ?',
                 (packed(positions), run_id))
        closure = _pending_closure(db, run_id)
        if closure is not None:
            _evaluate_closure(db, run_id, closure)
        _settle_if_complete(db, run_id)
        return _arrival_document(db, run_id, grp)


def passage_view(db, run_id):
    identifier(run_id, 'run_id')
    with transaction(db, write=False):
        run = ensure_split_run(db, run_id)
        active = read_active_route(db, run_id)
        groups = {}
        for grp in GROUPS:
            row = _group_rows(db, run_id)[grp]
            permit_row = None
            if row['permit_id'] is not None:
                permit_row = _read_permit(db, row['permit_id'])
            groups[grp] = {'status': row['status'], 'passage': json.loads(row['passage']),
                           'permit': _permit_document(permit_row),
                           'arrival': _arrival_document(db, run_id, grp),
                           'cancelled_by': row['cancelled_by']}
        closure = _pending_closure(db, run_id)
        cue = None
        if run['settled'] == 1 and active.commands:
            from broadcast.playback import current_cue
            credential = current_cue(active)
            cue = None if credential is None else credential.data()
        return {'run_id': run_id, 'policy': run['policy'],
                'positions': active.positions.data(), 'groups': groups,
                'change_request_id': None if closure is None else closure['request_id'],
                'cue': cue}


def first_passage_snapshot(db, run_id):
    row = read_passage_run(db, run_id, required=False)
    if row is None or row['first_broadcast_id'] is None:
        return None
    groups = {}
    for grp in GROUPS:
        group = _group_rows(db, run_id)[grp]
        permit = None
        if group['permit_id'] is not None:
            permit = _permit_document(_read_permit(db, group['permit_id']))
        groups[grp] = {'status': group['status'], 'passage': json.loads(group['passage']),
                       'permit': permit, 'arrival': _arrival_document(db, run_id, grp),
                       'cancelled_by': group['cancelled_by']}
    activation = None
    closure = db.execute("SELECT * FROM passage_closures WHERE status = 'activated' AND run_id = ?",
                         (run_id,)).fetchone()
    if closure is not None:
        active = read_active_route(db, run_id)
        tail = json.loads(closure['tail_commands']) if closure['tail_commands'] is not None else []
        activation = {'change_request_id': closure['request_id'], 'map_id': closure['map_id'],
                      'positions': active.positions.data(), 'tail_commands': tail}
    return {'first_broadcast_id': row['first_broadcast_id'], 'policy': row['policy'],
            'groups': groups, 'activation': activation}
