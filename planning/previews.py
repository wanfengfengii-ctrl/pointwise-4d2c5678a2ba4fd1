import json
from dataclasses import dataclass
from uuid import uuid4

from maps.revisions import read_revision
from planning.reachability import find_common_route
from planning.route import NoCommonRoute, RouteInput, RoutePlan, build_route_plan
from venue import BusinessError, packed, transaction


@dataclass(frozen=True)
class Preview:
    preview_id: str
    plan: RoutePlan

    def data(self):
        return {'preview_id': self.preview_id, **self.plan.data()}


def initialize_preview_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS previews (
        preview_id TEXT PRIMARY KEY,
        map_id TEXT NOT NULL REFERENCES map_revisions(map_id),
        start TEXT NOT NULL,
        targets TEXT NOT NULL,
        commands TEXT NOT NULL
    )''')


def create_preview(db, route):
    layout = read_revision(db, route.map_id)
    try:
        plan = find_common_route(layout, route)
    except NoCommonRoute as exc:
        raise BusinessError(422, 'no_common_route', map_id=route.map_id) from exc
    preview = Preview(uuid4().hex, plan)
    with transaction(db):
        db.execute('INSERT INTO previews VALUES (?, ?, ?, ?, ?)',
                   (preview.preview_id, route.map_id, packed(route.start.data()),
                    packed(route.targets.data()), packed(plan.commands)))
    return preview


def read_openable_preview(db, preview_id):
    row = db.execute('SELECT * FROM previews WHERE preview_id = ?', (preview_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'preview_not_found', preview_id=preview_id)
    route = RouteInput.parse({'map_id': row['map_id'], 'start': json.loads(row['start']),
                              'targets': json.loads(row['targets'])})
    return Preview(preview_id, build_route_plan(route, json.loads(row['commands'])))
