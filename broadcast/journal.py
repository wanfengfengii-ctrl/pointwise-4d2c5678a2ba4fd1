import json
from dataclasses import dataclass

from broadcast.positions import GroupPositions
from venue import packed


@dataclass(frozen=True)
class PlaybackEvent:
    run_id: str
    request_id: str
    sequence: int
    generation: int
    map_id: str
    command: str
    before: GroupPositions
    after: GroupPositions

    def data(self):
        return {**vars(self), 'before': self.before.data(), 'after': self.after.data()}


def initialize_journal_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS playback_journal (
        run_id TEXT NOT NULL REFERENCES active_routes(run_id),
        sequence INTEGER NOT NULL CHECK(sequence > 0),
        request_id TEXT NOT NULL UNIQUE,
        document TEXT NOT NULL,
        PRIMARY KEY(run_id, sequence)
    )''')


def append_playback(db, event):
    db.execute('INSERT INTO playback_journal VALUES (?, ?, ?, ?)',
               (event.run_id, event.sequence, event.request_id, packed(event.data())))


def read_playback_prefix(db, run_id):
    rows = db.execute('SELECT document FROM playback_journal WHERE run_id = ? ORDER BY sequence', (run_id,))
    return [json.loads(row['document']) for row in rows]
