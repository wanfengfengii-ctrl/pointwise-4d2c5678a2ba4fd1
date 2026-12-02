import argparse
from http.server import ThreadingHTTPServer

from broadcast.activation import activate_change, activate_opening, initialize_activation_schema, read_active_route
from broadcast.journal import initialize_journal_schema, read_playback_prefix
from broadcast.passages import (first_passage_snapshot, first_passage_window, initialize_passage_schema,
                                is_split_run, issue_permit, passage_view, play_first_passage,
                                read_passage_closure, record_arrival, submit_passage_closure)
from broadcast.playback import CueCredential, issue_next_cue, play_broadcast
from broadcast.receipts import initialize_receipt_schema, read_activation_receipt
from venue import BusinessError, JSONHandler, database, fields, identifier, transaction


def initialize_desk(path):
    with database(path) as db:
        initialize_activation_schema(db)
        initialize_receipt_schema(db)
        initialize_journal_schema(db)
        initialize_passage_schema(db)


def read_close_snapshot(db, run_id):
    with transaction(db, write=False):
        active = read_active_route(db, run_id)
        snapshot = {**active.progress(), 'preview_id': active.opening['preview_id'],
                    'events': read_playback_prefix(db, run_id)}
        snapshot['first_passage'] = first_passage_snapshot(db, run_id)
        return snapshot


class DeskHandler(JSONHandler):
    def route(self, method, parts, body):
        with database(self.server.db_path) as db:
            match method, parts:
                case 'GET', ('runs', run_id, 'next'):
                    run_id = identifier(run_id, 'run_id')
                    if first_passage_window(db, run_id):
                        active = read_active_route(db, run_id)
                        return 202, {**active.progress(), 'cue': None}
                    return 200, issue_next_cue(db, run_id)
                case 'POST', ('broadcasts',):
                    fields(body, ('run_id', 'request_id', 'credential'))
                    run_id = identifier(body['run_id'], 'run_id')
                    request_id = identifier(body['request_id'], 'request_id')
                    credential = CueCredential.parse(body['credential'])
                    if is_split_run(db, run_id):
                        receipt = play_first_passage(db, read_active_route(db, run_id),
                                                     request_id, credential)
                        if receipt is None:
                            tail = play_broadcast(db, run_id, request_id, credential)
                            return (200 if tail.event is not None else 409), tail.data()
                        return 200, receipt
                    receipt = play_broadcast(db, run_id, request_id, credential)
                    return (200 if receipt.event is not None else 409), receipt.data()
                case 'POST', ('passage-permits',):
                    return 200, issue_permit(db, body)
                case 'POST', ('passage-arrivals',):
                    return 200, record_arrival(db, body)
                case 'GET', ('runs', run_id, 'passage'):
                    return 200, passage_view(db, identifier(run_id, 'run_id'))
                case 'POST', ('internal', 'passage-closures',):
                    result = submit_passage_closure(db, body)
                    return (202 if result['status'] == 'pending' else 200), result
                case 'GET', ('internal', 'passage-closures', request_id):
                    result = read_passage_closure(db, identifier(request_id, 'request_id'))
                    return (202 if result['status'] == 'pending' else 200), result
                case 'GET', ('internal', 'runs', run_id, 'first-passage'):
                    run_id = identifier(run_id, 'run_id')
                    snapshot = first_passage_snapshot(db, run_id)
                    if snapshot is None:
                        raise BusinessError(404, 'passage_not_found', run_id=run_id)
                    return 200, snapshot
                case 'POST', ('internal', 'openings'):
                    return 200, activate_opening(db, body)
                case 'POST', ('internal', 'changes'):
                    return 200, activate_change(db, body).data()
                case 'GET', ('internal', 'changes', request_id):
                    receipt = read_activation_receipt(db, identifier(request_id, 'request_id'))
                    if receipt is None:
                        raise BusinessError(404, 'activation_not_found', request_id=request_id)
                    return 200, receipt.data()
                case 'GET', ('internal', 'runs', run_id, 'progress'):
                    return 200, read_active_route(db, identifier(run_id, 'run_id')).progress()
                case 'GET', ('internal', 'runs', run_id, 'close-snapshot'):
                    return 200, read_close_snapshot(db, identifier(run_id, 'run_id'))
                case _:
                    raise BusinessError(404, 'endpoint_not_found')


def serve_desk(path, port=8121):
    initialize_desk(path)
    server = ThreadingHTTPServer(('127.0.0.1', port), DeskHandler)
    server.db_path = path
    return server


def main():
    parser = argparse.ArgumentParser(description='青栎展馆播音台')
    parser.add_argument('--db', required=True)
    parser.add_argument('--port', type=int, default=8121)
    args = parser.parse_args()
    with serve_desk(args.db, args.port) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
