"""Start the two local services or exercise the ordinary route on the passage maps."""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock
import unittest

from broadcast.service import serve_desk
from runs.service import DispatchHandler, serve_dispatch
from tests.support import FieldTest, Node, emit_scenario, map_document
from venue import JSONHandler, LinkUnavailable, exchange, url_path


ARRIVAL_STATIONS = {'甲': 'U', '乙': 'V'}


def passage_maps():
    closure = map_document('passage-closure', [
        ('U', '黄', 'A'), ('V', '黄', 'B'), ('U', '绿', 'A'), ('T', '绿', 'B'),
    ], order=['黄', '绿'])
    no_tail = map_document('passage-no-tail', [('U', '黄', 'A')])
    for document in (closure, no_tail):
        document['closed_passages'] = [['T', 'V']]
    return closure, no_tail


class WriteGate:
    def __init__(self, upstream, path, *, hold, drop):
        self.upstream = upstream
        self.path = path
        self.drop = drop
        self.entered = Event()
        self.release = Event()
        self.completed = Event()
        self.reply = None
        self.lock = Lock()
        if not hold:
            self.release.set()

    def claim(self, method, path):
        with self.lock:
            if method != 'POST' or path != self.path or self.entered.is_set():
                return False
            self.entered.set()
            return True


class WriteRelay(JSONHandler):
    def route(self, method, parts, body):
        gate = self.server.gate
        path = url_path(*parts)
        matched = gate.claim(method, path)
        if matched and not gate.release.wait(5):
            return 504, {'error': 'gate_timeout'}
        reply = exchange(gate.upstream, method, path, body)
        if matched:
            gate.reply = reply
            gate.completed.set()
            if gate.drop:
                return None
        return reply


@contextmanager
def relay_write(upstream, path, *, hold=False, drop=False):
    gate = WriteGate(upstream, path, hold=hold, drop=drop)
    server = ThreadingHTTPServer(('127.0.0.1', 0), WriteRelay)
    server.gate = gate
    node = Node(server)
    try:
        yield node.url, gate
    finally:
        gate.release.set()
        node.stop()


class OrdinaryPassageExample(FieldTest):
    def test_ordinary_route_on_passage_maps(self):
        closure, no_tail = passage_maps()
        self.opening()
        self.publish(closure)
        self.publish(no_tail)
        cue = self.next_cue()['cue']
        body = {'run_id': 'day', 'request_id': 'example-first', 'credential': cue}
        with relay_write(self.desk.url, '/broadcasts', drop=True) as (proxy, gate):
            with self.assertRaises(LinkUnavailable):
                exchange(proxy, 'POST', '/broadcasts', body)
            self.assertTrue(gate.completed.is_set())
            status, original = gate.reply
            self.assertEqual(status, 200, original)
        self.restart_desk()
        self.assertEqual(self.work('POST', '/broadcasts', body), original)
        rejected = self.change('example-no-tail', no_tail['map_id'], status=422)
        self.assertEqual(rejected['last_confirmed_map_id'], 'morning')
        switched = self.change('example-closure', closure['map_id'])
        self.assertEqual(switched['evidence']['commands'], ['黄'])
        self.play('example-last')
        sealed = self.close()
        book = self.review(sealed['review_id'])
        observed = [[event['command'], event['map_id'], event['after']] for event in book['events']]
        expected = [['青', 'morning', ['U', 'V']], ['黄', closure['map_id'], ['A', 'B']]]
        self.assertEqual(observed, expected)
        self.restart_dispatch()
        self.assertEqual(self.review(sealed['review_id']), book)
        emit_scenario('ordinary-passage-maps', closure, ['黄'], switched['evidence']['commands'],
                      expected, observed, ['broadcast/playback.py', 'review/timeline.py'],
                      '普通场按整步实播推进，先到 U、V，再听黄到集合点')


class RuntimeDispatchHandler(DispatchHandler):
    def route(self, method, parts, body):
        if method == 'GET' and parts == ('ready',):
            return 200, {'status': 'ready', 'desk_port': self.server.desk_port}
        return super().route(method, parts, body)


def serve(directory, port):
    directory.mkdir(parents=True, exist_ok=True)
    desk = Node(serve_desk(directory / 'desk.sqlite3', 0))
    try:
        with serve_dispatch(directory / 'dispatch.sqlite3', desk.url, port) as dispatch:
            dispatch.RequestHandlerClass = RuntimeDispatchHandler
            dispatch.desk_port = desk.server.server_port
            dispatch.serve_forever()
    finally:
        desk.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest='action', required=True)
    subcommands.add_parser('exercise')
    start = subcommands.add_parser('serve')
    start.add_argument('--host', choices=['127.0.0.1'], default='127.0.0.1')
    start.add_argument('--port', type=int, default=8120)
    start.add_argument('--data-dir', type=Path, default=Path('.pointwise-data'))
    args = parser.parse_args()
    if args.action == 'exercise':
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(OrdinaryPassageExample)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    try:
        serve(args.data_dir, args.port)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
