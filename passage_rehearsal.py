"""Start the two local services or exercise the ordinary route on the passage maps."""
import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock
import unittest

from broadcast.service import serve_desk
from runs.service import DispatchHandler, serve_dispatch
from tests.support import FieldTest, Node, emit_scenario, example_maps, map_document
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


class SplitPassageExample(FieldTest):
    def open_split(self, policy):
        self.publish(example_maps()[0])
        preview = self.preview()
        return self.control('POST', '/runs',
                            {'run_id': 'day', 'preview_id': preview['preview_id'],
                             'split_first': True, 'policy': policy})

    def first_broadcast(self):
        cue = self.next_cue()['cue']
        return self.play('split-first', cue)

    def passage(self):
        return self.work('GET', url_path('runs', 'day', 'passage'))

    def permit(self, request_id, grp):
        return self.work('POST', '/passage-permits',
                         {'run_id': 'day', 'request_id': request_id,
                          'first_broadcast_id': 'split-first', 'group': grp})

    def arrive_body(self, request_id, grp, permit_id, station):
        return {'run_id': 'day', 'request_id': request_id,
                'first_broadcast_id': 'split-first', 'group': grp,
                'permit_id': permit_id, 'station': station}

    def test_on_broadcast_then_per_group_and_no_tail(self):
        closure, no_tail = passage_maps()
        self.publish(closure)
        self.publish(no_tail)
        # 情形一：同时准行，计划封闭 T→V，甲乙分别持准行实到 U、V 后按「黄」续播
        self.open_split('on_broadcast')
        self.first_broadcast()
        view = self.passage()
        permits = {grp: view['groups'][grp]['permit'] for grp in ('甲', '乙')}
        self.assertEqual(self.control('POST', '/changes',
                                      {'run_id': 'day', 'request_id': 'close-1',
                                       'map_id': closure['map_id']}, status=202)['status'], 'pending')
        alpha_body = self.arrive_body('arr-a', '甲', permits['甲']['permit_id'], 'U')
        # 乙实到成功但呼叫方失答：原库重开后同号同参复领同一原执
        with relay_write(self.desk.url, '/passage-arrivals', drop=True) as (proxy, gate):
            with self.assertRaises(LinkUnavailable):
                exchange(proxy, 'POST', '/passage-arrivals', alpha_body)
            self.assertTrue(gate.completed.is_set())
            status, original = gate.reply
            self.assertEqual(status, 200, original)
        self.restart_desk()
        self.assertEqual(self.work('POST', '/passage-arrivals', alpha_body), original)
        # 甲到 U、乙未实到时改线仍待核且无续令
        self.assertEqual(self.control('GET', url_path('changes', 'close-1'),
                                      status=202)['status'], 'pending')
        self.assertIsNone(self.passage()['cue'])
        beta_body = self.arrive_body('arr-b', '乙', permits['乙']['permit_id'], 'V')
        self.work('POST', '/passage-arrivals', beta_body)
        switched = self.control('GET', url_path('changes', 'close-1'))
        self.assertEqual(switched['evidence']['commands'], ['黄'])
        self.play('tail-yellow')
        sealed = self.close('close-run-1')
        book = self.review(sealed['review_id'])
        observed = [[event['command'], event['map_id'], event['after']] for event in book['events']]
        expected = [['青', 'morning', ['S', 'T']], ['黄', closure['map_id'], ['A', 'B']]]
        self.assertEqual(observed, expected)
        self.assertEqual(book['first_passage']['first_broadcast_id'], 'split-first')
        self.assertEqual(book['activation']['change_request_id'], 'close-1')
        emit_scenario('split-passage-on-broadcast', closure, ['黄'],
                      switched['evidence']['commands'], expected, observed,
                      ['broadcast/passages.py', 'planning/split_changes.py', 'review/timeline.py'],
                      '同时准行场：首播固定两条原边不推进，各持准行实到 U、V 后按黄续播')

        # 情形二：逐组领取，封道先成立，乙留 T，按「绿」续播
        preview = self.preview()
        self.control('POST', '/runs',
                     {'run_id': 'day2', 'preview_id': preview['preview_id'],
                      'split_first': True, 'policy': 'per_group'})
        cue = self.work('GET', url_path('runs', 'day2', 'next'))['cue']
        self.work('POST', '/broadcasts',
                  {'run_id': 'day2', 'request_id': 'split-first-2', 'credential': cue})
        permit_a = self.work('POST', '/passage-permits',
                             {'run_id': 'day2', 'request_id': 'p-a',
                              'first_broadcast_id': 'split-first-2', 'group': '甲'})
        self.control('POST', '/changes',
                     {'run_id': 'day2', 'request_id': 'close-2', 'map_id': closure['map_id']},
                     status=202)
        # 受封边 T→V 上不得新发准行
        self.work('POST', '/passage-permits',
                  {'run_id': 'day2', 'request_id': 'p-b',
                   'first_broadcast_id': 'split-first-2', 'group': '乙'}, status=409)
        self.work('POST', '/passage-arrivals',
                  {'run_id': 'day2', 'request_id': 'arr2-a',
                   'first_broadcast_id': 'split-first-2', 'group': '甲',
                   'permit_id': permit_a['permit_id'], 'station': 'U'})
        green = self.control('GET', url_path('changes', 'close-2'))
        self.assertEqual(green['evidence']['commands'], ['绿'])
        view2 = self.work('GET', url_path('runs', 'day2', 'passage'))
        self.assertEqual(view2['groups']['乙']['status'], 'cancelled')
        self.assertEqual(view2['positions'], ['U', 'T'])
        self.play('tail-green', run_id='day2')
        sealed2 = self.control('POST', url_path('runs', 'day2', 'close'),
                               {'request_id': 'close-run-2'})
        book2 = self.review(sealed2['review_id'])
        self.assertEqual([e['command'] for e in book2['events']], ['青', '绿'])

        # 情形三：无共同尾路封道被拒，未领旧腿恢复资格，原图续播
        self.control('POST', '/runs',
                     {'run_id': 'day3', 'preview_id': preview['preview_id'],
                      'split_first': True, 'policy': 'per_group'})
        cue3 = self.work('GET', url_path('runs', 'day3', 'next'))['cue']
        self.work('POST', '/broadcasts',
                  {'run_id': 'day3', 'request_id': 'split-first-3', 'credential': cue3})
        pa3 = self.work('POST', '/passage-permits',
                        {'run_id': 'day3', 'request_id': 'p3-a',
                         'first_broadcast_id': 'split-first-3', 'group': '甲'})
        self.work('POST', '/passage-arrivals',
                  {'run_id': 'day3', 'request_id': 'a3-a',
                   'first_broadcast_id': 'split-first-3', 'group': '甲',
                   'permit_id': pa3['permit_id'], 'station': 'U'})
        rejected = self.control('POST', '/changes',
                                {'run_id': 'day3', 'request_id': 'no-tail',
                                 'map_id': no_tail['map_id']}, status=422)
        self.assertEqual(rejected['error'], 'no_common_route')
        pb3 = self.work('POST', '/passage-permits',
                        {'run_id': 'day3', 'request_id': 'p3-b',
                         'first_broadcast_id': 'split-first-3', 'group': '乙'})
        self.work('POST', '/passage-arrivals',
                  {'run_id': 'day3', 'request_id': 'a3-b',
                   'first_broadcast_id': 'split-first-3', 'group': '乙',
                   'permit_id': pb3['permit_id'], 'station': 'V'})
        self.assertEqual(self.work('GET', url_path('runs', 'day3', 'next'))['cue']['command'], '黄')
        emit_scenario('split-passage-no-tail', no_tail, 'rejected', rejected['status'],
                      'no_common_route', rejected['error'],
                      ['broadcast/passages.py', 'planning/split_changes.py'],
                      '无共同尾路封道拒绝后恢复未领旧腿，两组在原图听黄到齐')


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
        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite([
            loader.loadTestsFromTestCase(OrdinaryPassageExample),
            loader.loadTestsFromTestCase(SplitPassageExample),
        ])
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    try:
        serve(args.data_dir, args.port)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
