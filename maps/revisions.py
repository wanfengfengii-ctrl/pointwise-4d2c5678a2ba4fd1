import json

from maps.closures import validate_passages
from maps.layout import build_layout
from venue import BusinessError, packed, transaction


def initialize_map_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS map_revisions (
        map_id TEXT PRIMARY KEY,
        document TEXT NOT NULL
    )''')


def publish_revisions(db, documents, *, conflict='map_conflict'):
    layouts = [validate_passages(document) for document in documents]
    with transaction(db):
        for layout in layouts:
            row = db.execute('SELECT document FROM map_revisions WHERE map_id = ?',
                             (layout.map_id,)).fetchone()
            document = packed(layout.data())
            if row is None:
                db.execute('INSERT INTO map_revisions VALUES (?, ?)', (layout.map_id, document))
            elif row['document'] != document:
                raise BusinessError(409, conflict, map_id=layout.map_id)
    return layouts


def publish_revision(db, document):
    return publish_revisions(db, [document])[0]


def read_revision(db, map_id):
    row = db.execute('SELECT document FROM map_revisions WHERE map_id = ?', (map_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'map_not_found', map_id=map_id)
    return build_layout(json.loads(row['document']))
