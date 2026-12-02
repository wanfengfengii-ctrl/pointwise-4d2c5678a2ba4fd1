"""分组场计划封道：调度侧只受理一笔，结局以台端实际成立为准。"""
import json
from dataclasses import dataclass

from maps.revisions import read_revision
from runs.session import confirm_generation, read_session
from venue import BusinessError, LinkUnavailable, packed, transaction


@dataclass(frozen=True)
class SplitChangeRequest:
    request_id: str
    run_id: str
    map_id: str


def initialize_split_change_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS split_changes (
        request_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES sessions(run_id),
        map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
        result TEXT
    )''')


def _load(db, request_id):
    row = db.execute('SELECT * FROM split_changes WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'change_not_found', request_id=request_id)
    return row


def _result_from_receipt(request, receipt, confirmed_map_id):
    desk_status = receipt['status']
    status = {'activated': 'confirmed', 'rejected': 'rejected'}.get(desk_status, desk_status)
    result = {**vars(request), 'status': status, 'last_confirmed_map_id': confirmed_map_id,
              'evidence': receipt}
    if receipt.get('error') is not None:
        result['error'] = receipt['error']
    return result


def _settle(db, desk, row, *, deliver):
    request = SplitChangeRequest(row['request_id'], row['run_id'], row['map_id'])
    if row['result'] is not None:
        return json.loads(row['result'])
    session = read_session(db, request.run_id)
    layout = read_revision(db, request.map_id)
    receipt = None
    try:
        receipt = desk.passage_closure_receipt(request.request_id)
        if receipt is None and deliver:
            receipt = desk.submit_passage_closure(
                {'request_id': request.request_id, 'run_id': request.run_id, 'map': layout.data()})
    except LinkUnavailable:
        receipt = None
    if receipt is None or receipt.get('status') == 'pending':
        return {**vars(request), 'status': 'pending',
                'last_confirmed_map_id': session.confirmed_map_id}
    with transaction(db):
        row = _load(db, request.request_id)
        if row['result'] is not None:
            return json.loads(row['result'])
        if receipt['status'] == 'activated':
            confirm_generation(db, request.run_id, request.map_id, receipt['generation'])
        confirmed = read_session(db, request.run_id).confirmed_map_id
        result = _result_from_receipt(request, receipt, confirmed)
        db.execute('UPDATE split_changes SET result = ? WHERE request_id = ?',
                   (packed(result), request.request_id))
        return result


def submit_split_change(db, desk, request):
    with transaction(db):
        try:
            row = _load(db, request.request_id)
        except BusinessError as exc:
            if exc.status != 404:
                raise
            session = read_session(db, request.run_id)
            if session.status != 'open':
                raise BusinessError(409, 'run_not_open', run_id=request.run_id)
            layout = read_revision(db, request.map_id)
            passage = desk.passage_view(request.run_id)
            if passage.get('change_request_id'):
                raise BusinessError(409, 'closure_already_requested', run_id=request.run_id)
            originals = {tuple(group['passage']) for group in passage['groups'].values()}
            if not (originals & {tuple(pair) for pair in layout.closed_passages}):
                raise BusinessError(409, 'closure_missed_passage', run_id=request.run_id)
            db.execute('INSERT INTO split_changes (request_id, run_id, map_id) VALUES (?, ?, ?)',
                       (request.request_id, request.run_id, request.map_id))
            row = _load(db, request.request_id)
        if (row['run_id'], row['map_id']) != (request.run_id, request.map_id):
            raise BusinessError(409, 'request_conflict', request_id=request.request_id)
    return _settle(db, desk, row, deliver=True)


def read_split_change(db, desk, request_id):
    return _settle(db, desk, _load(db, request_id), deliver=False)
