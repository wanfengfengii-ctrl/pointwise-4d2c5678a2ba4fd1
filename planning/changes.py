import json
from dataclasses import dataclass

from broadcast.positions import GroupPositions
from maps.closures import validate_change_stations
from maps.revisions import read_revision
from planning.confirm import assess_activation_evidence
from planning.reachability import find_common_route
from planning.route import NoCommonRoute, RouteInput
from runs.session import confirm_generation, read_session
from venue import BusinessError, LinkUnavailable, packed, transaction


@dataclass(frozen=True)
class ChangeRequest:
    request_id: str
    run_id: str
    map_id: str


@dataclass(frozen=True)
class ChangeRecord:
    request: ChangeRequest
    result: dict | None

    def data(self, confirmed_map_id):
        if self.result is not None:
            return self.result
        return {**vars(self.request), 'status': 'pending', 'last_confirmed_map_id': confirmed_map_id}


def initialize_change_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS changes (
        request_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES sessions(run_id),
        map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
        result TEXT
    )''')


def load_record(db, request_id):
    row = db.execute('SELECT * FROM changes WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'change_not_found', request_id=request_id)
    request = ChangeRequest(row['request_id'], row['run_id'], row['map_id'])
    result = None if row['result'] is None else json.loads(row['result'])
    return ChangeRecord(request, result)


def propose_change(desk, request, layout, targets):
    progress = desk.progress(request.run_id)
    try:
        positions = GroupPositions.parse(progress.get('positions'), 'positions')
    except BusinessError as exc:
        raise LinkUnavailable('invalid desk positions') from exc
    seq, generation = progress.get('sequence'), progress.get('generation')
    if (progress.get('run_id') != request.run_id or progress.get('targets') != targets.data()
            or type(seq) is not int or seq < 0 or type(generation) is not int or generation < 1):
        raise LinkUnavailable('invalid desk progress')
    basis = {'positions': positions.data(), 'sequence': seq, 'generation': generation}
    commands = None
    try:
        validate_change_stations(layout, positions, targets)
        commands = list(find_common_route(layout, RouteInput(layout.map_id, positions, targets)).commands)
    except NoCommonRoute:
        pass
    except BusinessError as exc:
        if exc.body['error'] != 'change_station_missing':
            raise
    return {'request_id': request.request_id, 'run_id': request.run_id,
            'map': layout.data(), 'basis': basis, 'commands': commands}


def settle_change(db, desk, record, *, deliver):
    request = record.request
    if record.result is not None:
        return record.result
    session = read_session(db, request.run_id)
    layout = read_revision(db, request.map_id)
    try:
        raw = desk.change_receipt(request.request_id)
        if raw is None and deliver:
            raw = desk.activate(propose_change(desk, request, layout, session.targets))
    except LinkUnavailable:
        raw = None
    evidence = assess_activation_evidence(request, raw, layout, session.targets)
    if evidence is None:
        with transaction(db, write=False):
            current = load_record(db, request.request_id)
            return current.data(read_session(db, request.run_id).confirmed_map_id)
    with transaction(db):
        current = load_record(db, request.request_id)
        if current.result is not None:
            return current.result
        if evidence.status == 'activated':
            confirm_generation(db, request.run_id, request.map_id, evidence.generation)
        confirmed = read_session(db, request.run_id).confirmed_map_id
        result = {**vars(request), 'status': 'confirmed' if evidence.status == 'activated' else 'rejected',
                  'last_confirmed_map_id': confirmed, 'evidence': evidence.data()}
        if evidence.error is not None:
            result['error'] = evidence.error
        db.execute('UPDATE changes SET result = ? WHERE request_id = ?', (packed(result), request.request_id))
        return result


def submit_change(db, desk, request):
    with transaction(db):
        try:
            record = load_record(db, request.request_id)
        except BusinessError as exc:
            if exc.status != 404:
                raise
            session = read_session(db, request.run_id)
            if session.status != 'open':
                raise BusinessError(409, 'run_not_open', run_id=request.run_id)
            read_revision(db, request.map_id)
            db.execute('INSERT INTO changes (request_id, run_id, map_id) VALUES (?, ?, ?)',
                       (request.request_id, request.run_id, request.map_id))
            record = ChangeRecord(request, None)
        if record.request != request:
            raise BusinessError(409, 'request_conflict', request_id=request.request_id)
    return settle_change(db, desk, record, deliver=True)


def read_change(db, desk, request_id):
    return settle_change(db, desk, load_record(db, request_id), deliver=False)
