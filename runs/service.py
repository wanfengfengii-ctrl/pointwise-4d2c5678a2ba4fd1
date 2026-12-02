import argparse
import json
from http.server import ThreadingHTTPServer
from pathlib import Path

from maps.revisions import initialize_map_schema, publish_revision, publish_revisions
from planning.changes import ChangeRequest, initialize_change_schema, read_change, submit_change
from planning.previews import create_preview, initialize_preview_schema
from planning.route import RouteInput
from planning.split_changes import (initialize_split_change_schema, read_split_change,
                                    submit_split_change, SplitChangeRequest)
from review.archive import initialize_review_schema
from review.readback import read_review
from runs.admission import open_run
from runs.lifecycle import close_run
from runs.session import initialize_session_schema, read_session
from venue import BusinessError, JSONHandler, LinkUnavailable, database, exchange, fields, identifier, url_path


class DeskClient:
    def __init__(self, base):
        self.base = base

    def call(self, method, path, body=None, *, missing=None):
        status, result = exchange(self.base, method, path, body)
        if status == 200 and isinstance(result, dict):
            return result
        if status == 404 and missing is not None and isinstance(result, dict) and result.get('error') == missing:
            return None
        raise LinkUnavailable(f'desk returned {status} for {path}')

    def opening(self, body):
        return self.call('POST', '/internal/openings', body)

    def progress(self, run_id):
        return self.call('GET', url_path('internal', 'runs', run_id, 'progress'))

    def activate(self, body):
        return self.call('POST', '/internal/changes', body)

    def change_receipt(self, request_id):
        return self.call('GET', url_path('internal', 'changes', request_id), missing='activation_not_found')

    def submit_passage_closure(self, body):
        return self.call('POST', '/internal/passage-closures', body)

    def passage_closure_receipt(self, request_id):
        return self.call('GET', url_path('internal', 'passage-closures', request_id),
                         missing='closure_not_found')

    def passage_view(self, run_id):
        return self.call('GET', url_path('runs', run_id, 'passage'))

    def first_passage(self, run_id):
        return self.call('GET', url_path('internal', 'runs', run_id, 'first-passage'),
                         missing='passage_not_found')

    def close_snapshot(self, run_id):
        return self.call('GET', url_path('internal', 'runs', run_id, 'close-snapshot'))


def initialize_dispatch(path):
    with database(path) as db:
        initialize_map_schema(db)
        initialize_preview_schema(db)
        initialize_session_schema(db)
        initialize_change_schema(db)
        initialize_split_change_schema(db)
        initialize_review_schema(db)


def load_example_data(path):
    initialize_dispatch(path)
    data_path = Path(__file__).resolve().parent.parent / 'examples' / 'maps.json'
    documents = json.loads(data_path.read_text(encoding='utf-8'))
    with database(path) as db:
        layouts = publish_revisions(db, documents, conflict='sample_conflict')
    return [layout.map_id for layout in layouts]


class DispatchHandler(JSONHandler):
    def route(self, method, parts, body):
        desk = self.server.desk
        with database(self.server.db_path) as db:
            match method, parts:
                case 'POST', ('maps',):
                    return 200, {'map_id': publish_revision(db, body).map_id}
                case 'POST', ('previews',):
                    return 200, create_preview(db, RouteInput.parse(body)).data()
                case 'POST', ('runs',):
                    fields(body, ('run_id', 'preview_id'), ('split_first', 'policy'))
                    split_first = body.get('split_first', False)
                    if type(split_first) is not bool:
                        raise BusinessError(400, 'invalid_fields', unexpected=['split_first'])
                    policy = body.get('policy', 'on_broadcast')
                    if policy not in ('on_broadcast', 'per_group'):
                        raise BusinessError(400, 'invalid_fields', unexpected=['policy'])
                    result = open_run(db, desk, identifier(body['run_id'], 'run_id'),
                                      identifier(body['preview_id'], 'preview_id'),
                                      split_first=split_first, policy=policy)
                    return (202 if result['status'] == 'pending' else 200), result
                case 'POST', ('changes',):
                    names = ('request_id', 'run_id', 'map_id')
                    fields(body, names)
                    request = ChangeRequest(*(identifier(body[name], name) for name in names))
                    with database(self.server.db_path) as lookup:
                        session = read_session(lookup, request.run_id)
                    if session.split_first:
                        result = submit_split_change(
                            db, desk,
                            SplitChangeRequest(request.request_id, request.run_id, request.map_id))
                    else:
                        result = submit_change(db, desk, request)
                    if result['status'] == 'pending':
                        return 202, result
                    if result['status'] == 'rejected':
                        return 422, result
                    return 200, result
                case 'GET', ('changes', request_id):
                    request_id = identifier(request_id, 'request_id')
                    with database(self.server.db_path) as lookup:
                        split_row = lookup.execute('SELECT 1 FROM split_changes WHERE request_id = ?',
                                                   (request_id,)).fetchone()
                    if split_row is not None:
                        result = read_split_change(db, desk, request_id)
                        if result['status'] == 'pending':
                            return 202, result
                        if result['status'] == 'rejected':
                            return 422, result
                        return 200, result
                    result = read_change(db, desk, request_id)
                    return (202 if result['status'] == 'pending' else 200), result
                case 'POST', ('runs', run_id, 'close'):
                    fields(body, ('request_id',), ('run_id',))
                    run_id = identifier(run_id, 'run_id')
                    if 'run_id' in body and body['run_id'] != run_id:
                        raise BusinessError(400, 'run_id_mismatch')
                    result = close_run(db, desk, run_id, identifier(body['request_id'], 'request_id'))
                    return (202 if result.get('status') == 'pending' else 200), result
                case 'GET', ('reviews', review_id):
                    return 200, read_review(db, identifier(review_id, 'review_id'))
                case _:
                    raise BusinessError(404, 'endpoint_not_found')


def serve_dispatch(path, desk_url, port=8120):
    initialize_dispatch(path)
    server = ThreadingHTTPServer(('127.0.0.1', port), DispatchHandler)
    server.db_path = path
    server.desk = DeskClient(desk_url)
    return server


def main():
    parser = argparse.ArgumentParser(description='青栎展馆调度')
    parser.add_argument('--db', required=True)
    parser.add_argument('--port', type=int, default=8120)
    parser.add_argument('--desk-url', default='http://127.0.0.1:8121')
    parser.add_argument('--examples', action='store_true', help='补齐示例图版并退出')
    args = parser.parse_args()
    if args.examples:
        try:
            print(json.dumps({'map_ids': load_example_data(args.db)}, ensure_ascii=False))
        except BusinessError as exc:
            parser.exit(1, json.dumps(exc.body, ensure_ascii=False) + '\n')
        return
    with serve_dispatch(args.db, args.desk_url, args.port) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
