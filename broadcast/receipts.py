import json
from dataclasses import dataclass

from venue import BusinessError, packed


@dataclass(frozen=True)
class PlaybackReceipt:
    request_id: str
    run_id: str
    credential: dict
    event: dict | None

    def data(self):
        body = {'request_id': self.request_id, 'run_id': self.run_id, 'credential': self.credential}
        if self.event is None:
            return {**body, 'error': 'stale_cue'}
        return {**body, 'event': self.event}


@dataclass(frozen=True)
class ActivationReceipt:
    request_id: str
    run_id: str
    map_id: str
    status: str
    positions: list
    sequence: int
    generation: int
    commands: list | None
    error: str | None = None

    def data(self):
        return dict(vars(self))


def initialize_receipt_schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS playback_receipts (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES active_routes(run_id),
            credential TEXT NOT NULL,
            event TEXT
        );
        CREATE TABLE IF NOT EXISTS activation_receipts (
            request_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES active_routes(run_id),
            map_id TEXT NOT NULL,
            evidence TEXT NOT NULL
        );
    ''')


def read_playback_receipt(db, request_id, run_id, credential):
    row = db.execute('SELECT * FROM playback_receipts WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    if row['run_id'] != run_id or row['credential'] != packed(credential):
        raise BusinessError(409, 'request_conflict', request_id=request_id)
    event = None if row['event'] is None else json.loads(row['event'])
    return PlaybackReceipt(request_id, run_id, credential, event)


def save_playback_receipt(db, receipt):
    event = None if receipt.event is None else packed(receipt.event)
    db.execute('INSERT INTO playback_receipts VALUES (?, ?, ?, ?)',
               (receipt.request_id, receipt.run_id, packed(receipt.credential), event))


def read_activation_receipt(db, request_id, *, run_id=None, map_id=None):
    row = db.execute('SELECT * FROM activation_receipts WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    if run_id is not None and (row['run_id'], row['map_id']) != (run_id, map_id):
        raise BusinessError(409, 'request_conflict', request_id=request_id)
    return ActivationReceipt(**json.loads(row['evidence']))


def save_activation_receipt(db, receipt):
    db.execute('INSERT INTO activation_receipts VALUES (?, ?, ?, ?)',
               (receipt.request_id, receipt.run_id, receipt.map_id, packed(receipt.data())))
