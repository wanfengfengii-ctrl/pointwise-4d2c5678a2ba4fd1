import json
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase

from broadcast.service import serve_desk
from runs.service import serve_dispatch
from venue import JSONHandler, exchange, url_path


EXAMPLES = Path(__file__).resolve().parent.parent / 'examples'
START = ['S', 'T']
TARGETS = ['A', 'B']


def example_maps():
    return json.loads((EXAMPLES / 'maps.json').read_text(encoding='utf-8'))


def map_document(map_id, edges, *, order=None):
    document = {'map_id': map_id, 'stations': ['S', 'T', 'U', 'V', 'A', 'B', 'X'],
                'edges': [{'source': source, 'command': command, 'destination': destination}
                          for source, command, destination in edges]}
    if order is not None:
        document['command_order'] = order
    return document


def emit_scenario(case_id, input_data, expected, actual, downstream_expected, downstream_actual,
                  code_paths, oracle):
    print('POINTWISE_SCENARIO ' + json.dumps({
        'case_id': case_id, 'input': input_data, 'expected': expected, 'actual': actual,
        'downstream_expected': downstream_expected, 'downstream_actual': downstream_actual,
        'code_paths': code_paths, 'oracle': oracle,
    }, ensure_ascii=False, sort_keys=True), flush=True)


class Node:
    def __init__(self, server):
        self.server = server
        self.url = f'http://127.0.0.1:{server.server_port}'
        self.thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        self.thread.start()

    def stop(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join()
        self.server.server_close()


class RelayState:
    def __init__(self, upstream):
        self.upstream = upstream
        self.partitioned = False
        self.drop_activation_response = False
        self.drop_opening_response = False
        self.pause_activation = False
        self.entered = Event()
        self.release = Event()
        self.offered = None
        self.committed = None


class RelayHandler(JSONHandler):
    def route(self, method, parts, body):
        state = self.server.state
        if state.partitioned:
            return 503, {'error': 'link_unavailable'}
        change = method == 'POST' and parts == ('internal', 'changes')
        opening = method == 'POST' and parts == ('internal', 'openings')
        if change and state.pause_activation:
            state.pause_activation = False
            state.offered = body
            state.entered.set()
            if not state.release.wait(7):
                return 504, {'error': 'relay_gate_timeout'}
        reply = exchange(state.upstream, method, url_path(*parts), body)
        if change and state.drop_activation_response:
            state.committed = reply
            state.drop_activation_response = False
            state.partitioned = True
            return None
        if opening and state.drop_opening_response:
            state.drop_opening_response = False
            return None
        return reply


class FieldTest(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.desk_db = Path(work.name) / 'desk.sqlite3'
        self.dispatch_db = Path(work.name) / 'dispatch.sqlite3'
        self.start_desk()
        self.link = RelayState(self.desk.url)
        server = ThreadingHTTPServer(('127.0.0.1', 0), RelayHandler)
        server.state = self.link
        self.relay = Node(server)
        self.addCleanup(self.relay.stop)
        self.start_dispatch()

    def start_desk(self):
        self.desk = Node(serve_desk(self.desk_db, 0))
        self.addCleanup(self.desk.stop)

    def restart_desk(self):
        self.desk.stop()
        self.start_desk()
        self.link.upstream = self.desk.url

    def start_dispatch(self):
        self.dispatch = Node(serve_dispatch(self.dispatch_db, self.relay.url, 0))
        self.addCleanup(self.dispatch.stop)

    def restart_dispatch(self):
        self.dispatch.stop()
        self.start_dispatch()

    def checked(self, base, method, path, body=None, *, status=200):
        actual, result = exchange(base, method, path, body)
        self.assertEqual(actual, status, result)
        return result

    def control(self, method, path, body=None, *, status=200):
        return self.checked(self.dispatch.url, method, path, body, status=status)

    def work(self, method, path, body=None, *, status=200):
        return self.checked(self.desk.url, method, path, body, status=status)

    def publish(self, layout, *, status=200):
        return self.control('POST', '/maps', layout, status=status)

    def preview(self, map_id='morning', *, start=START, targets=TARGETS, status=200):
        return self.control('POST', '/previews', {'map_id': map_id, 'start': start, 'targets': targets},
                            status=status)

    def open_preview(self, preview, run_id='day', *, status=200):
        return self.control('POST', '/runs', {'run_id': run_id, 'preview_id': preview['preview_id']}, status=status)

    def opening(self):
        self.publish(example_maps()[0])
        return self.open_preview(self.preview())

    def next_cue(self, run_id='day'):
        return self.work('GET', url_path('runs', run_id, 'next'))

    def play(self, request_id, cue=None, *, run_id='day', status=200):
        if cue is None:
            cue = self.next_cue(run_id)['cue']
        return self.work('POST', '/broadcasts', {'run_id': run_id, 'request_id': request_id,
                                                 'credential': cue}, status=status)

    def change(self, request_id='change-1', map_id='after-closure', *, status=200):
        return self.control('POST', '/changes', {'run_id': 'day', 'request_id': request_id, 'map_id': map_id}, status=status)

    def change_status(self, request_id='change-1', *, status=200):
        return self.control('GET', url_path('changes', request_id), status=status)

    def snapshot(self, run_id='day'):
        return self.work('GET', url_path('internal', 'runs', run_id, 'close-snapshot'))

    def close(self, request_id='close-1', *, run_id='day', status=200):
        return self.control('POST', url_path('runs', run_id, 'close'), {'request_id': request_id}, status=status)

    def review(self, review_id, *, status=200):
        return self.control('GET', url_path('reviews', review_id), status=status)

    @contextmanager
    def held_change(self, *, status=200):
        self.link.entered.clear()
        self.link.release.clear()
        self.link.pause_activation = True
        with ThreadPoolExecutor(max_workers=1) as workers:
            result = workers.submit(self.change, status=status)
            try:
                self.assertTrue(self.link.entered.wait(5), 'change never reached relay')
                yield result
            finally:
                self.link.release.set()
