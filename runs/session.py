import json
from dataclasses import dataclass

from broadcast.positions import GroupPositions
from venue import BusinessError, packed


@dataclass(frozen=True)
class Session:
    run_id: str
    preview_id: str
    initial_map_id: str
    start: GroupPositions
    targets: GroupPositions
    status: str
    confirmed_map_id: str
    confirmed_generation: int
    review_id: str | None
    split_first: bool = False
    policy: str | None = None


def initialize_session_schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS sessions (
            run_id TEXT PRIMARY KEY,
            preview_id TEXT NOT NULL REFERENCES previews(preview_id),
            initial_map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
            start TEXT NOT NULL,
            targets TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('opening', 'open', 'closed')),
            confirmed_map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
            confirmed_generation INTEGER NOT NULL,
            review_id TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS close_requests (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES sessions(run_id)
        );
    ''')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}
    if 'split_first' not in columns:
        db.execute("ALTER TABLE sessions ADD COLUMN split_first INTEGER NOT NULL DEFAULT 0")
    if 'policy' not in columns:
        db.execute('ALTER TABLE sessions ADD COLUMN policy TEXT')
    db.execute('''CREATE TABLE IF NOT EXISTS split_changes (
        request_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES sessions(run_id),
        map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
        result TEXT
    )''')


def read_session(db, run_id):
    row = db.execute('SELECT * FROM sessions WHERE run_id = ?', (run_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'run_not_found', run_id=run_id)
    values = dict(row)
    for name in ('start', 'targets'):
        values[name] = GroupPositions.parse(json.loads(values[name]), name)
    values['split_first'] = bool(values.get('split_first', 0))
    return Session(**values)


def prepare_session(db, run_id, preview, *, split_first=False, policy=None):
    route = preview.plan.route
    db.execute('''INSERT INTO sessions (run_id, preview_id, initial_map_id, start, targets,
                                       status, confirmed_map_id, confirmed_generation,
                                       split_first, policy)
                  VALUES (?, ?, ?, ?, ?, 'opening', ?, 0, ?, ?)
                  ON CONFLICT(run_id) DO NOTHING''',
               (run_id, preview.preview_id, route.map_id, packed(route.start.data()),
                packed(route.targets.data()), route.map_id, 1 if split_first else 0, policy))
    session = read_session(db, run_id)
    if session.preview_id != preview.preview_id:
        raise BusinessError(409, 'run_conflict', run_id=run_id)
    if session.split_first != split_first:
        raise BusinessError(409, 'run_conflict', run_id=run_id)
    return session


def mark_opened(db, run_id):
    db.execute("UPDATE sessions SET status = 'open', confirmed_generation = 1 "
               "WHERE run_id = ? AND status = 'opening'", (run_id,))


def confirm_generation(db, run_id, map_id, generation):
    db.execute('''UPDATE sessions SET confirmed_map_id = ?, confirmed_generation = ?
                  WHERE run_id = ? AND confirmed_generation < ?''',
               (map_id, generation, run_id, generation))


def bind_close_request(db, request_id, run_id):
    db.execute('INSERT INTO close_requests VALUES (?, ?) ON CONFLICT(request_id) DO NOTHING',
               (request_id, run_id))
    row = db.execute('SELECT run_id FROM close_requests WHERE request_id = ?', (request_id,)).fetchone()
    if row['run_id'] != run_id:
        raise BusinessError(409, 'request_conflict', request_id=request_id)


def record_close(db, run_id, review_id):
    cursor = db.execute("UPDATE sessions SET status = 'closed', review_id = ? "
                        "WHERE run_id = ? AND status = 'open'", (review_id, run_id))
    if cursor.rowcount != 1:
        raise BusinessError(409, 'run_not_open', run_id=run_id)
