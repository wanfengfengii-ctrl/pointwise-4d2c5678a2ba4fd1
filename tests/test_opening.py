from runs.service import load_example_data
from tests.support import FieldTest, emit_scenario, example_maps, map_document
from venue import BusinessError


class OpeningTests(FieldTest):
    def test_unique_route_opens(self):
        layout = example_maps()[0]
        self.assertEqual(self.publish(layout), {'map_id': 'morning'})
        preview = self.preview()
        self.assertEqual(preview['commands'], ['青', '黄'])
        opening = self.open_preview(preview)
        desk = self.next_cue()
        self.assertEqual(opening['status'], 'opened')
        self.assertEqual(opening['commands'], ['青', '黄'])
        observed = {'map_id': desk['map_id'], 'positions': desk['positions'], 'command': desk['cue']['command']}
        expected = {'map_id': 'morning', 'positions': ['S', 'T'], 'command': '青'}
        self.assertEqual(observed, expected)
        emit_scenario('V1', layout, ['青', '黄'], preview['commands'], expected, observed,
                      ['planning/reachability.py', 'runs/admission.py', 'broadcast/activation.py'],
                      'S、T 只能同听青到 U、V，随后同听黄到 A、B')

    def test_pair_state(self):
        layout = map_document('pair', [('S', '蓝', 'U'), ('T', '蓝', 'X'), ('S', '青', 'U'),
                                      ('T', '青', 'V'), ('U', '黄', 'A'), ('V', '黄', 'B'),
                                      ('X', '蓝', 'X')], order=['蓝', '青', '黄'])
        self.publish(layout)
        preview = self.preview('pair')
        self.assertEqual(preview['commands'], ['青', '黄'])
        self.open_preview(preview)
        first = self.play('first')['event']
        self.assertEqual(first['after'], ['U', 'V'])
        self.assertEqual(first['command'], '青')
        self.assertEqual(self.play('last')['event']['after'], ['A', 'B'])
        emit_scenario('V1.pair_state', layout, ['青', '黄'], preview['commands'], ['U', 'V'], first['after'],
                      ['planning/reachability.py', 'broadcast/positions.py', 'broadcast/playback.py'],
                      '手工枚举蓝得到 U、X 且无共同后步，青得到 U、V 可接黄')

    def test_fixed_order(self):
        layout = map_document('ordered', [('S', '蓝', 'A'), ('T', '蓝', 'B'),
                                          ('S', '白', 'A'), ('T', '白', 'B')], order=['白', '蓝'])
        self.publish(layout)
        for _ in range(2):
            self.assertEqual(self.preview('ordered')['commands'], ['白'])
        self.restart_dispatch()
        preview = self.preview('ordered')
        self.open_preview(preview)
        self.assertEqual(self.next_cue()['cue']['command'], '白')

    def test_empty_route_and_unopenable_preview(self):
        self.publish(example_maps()[0])
        preview = self.preview(start=['A', 'B'])
        self.assertEqual(preview['commands'], [])
        self.open_preview(preview)
        self.assertIsNone(self.next_cue()['cue'])
        no_route = self.preview(start=['T', 'S'], status=422)
        self.assertEqual(no_route['error'], 'no_common_route')
        self.assertNotIn('preview_id', no_route)
        missing = self.open_preview({'preview_id': 'missing'}, run_id='other', status=404)
        self.assertEqual(missing['error'], 'preview_not_found')
        self.assertEqual(self.work('GET', '/runs/other/next', status=404)['error'], 'run_not_found')
        self.assertEqual(self.preview(start=['missing', 'T'], status=400)['error'], 'unknown_station')

    def test_pinned_preview_and_open_retry(self):
        old, new = example_maps()
        self.publish(old)
        preview = self.preview()
        self.publish(new)
        self.link.drop_opening_response = True
        self.assertEqual(self.open_preview(preview, status=202)['status'], 'pending')
        first = self.play('opening-first')['event']
        self.assertEqual((first['map_id'], first['command']), ('morning', '青'))
        self.restart_dispatch()
        self.restart_desk()
        opened = self.open_preview(preview)
        self.assertEqual(opened['commands'], ['青', '黄'])
        self.assertEqual(self.next_cue()['positions'], ['U', 'V'])
        self.assertEqual(self.next_cue()['cue']['command'], '黄')
        new_preview = self.preview('after-closure')
        self.assertEqual(self.open_preview(new_preview, status=409)['error'], 'run_conflict')

    def test_init_reentry_and_user_map(self):
        self.assertEqual(load_example_data(self.dispatch_db), ['morning', 'after-closure'])
        preview = self.preview()
        self.open_preview(preview)
        first = self.next_cue()['cue']
        played = self.play('init-play', first)
        self.publish(map_document('staff-map', [('S', '蓝', 'A'), ('T', '蓝', 'B')]))
        self.assertEqual(load_example_data(self.dispatch_db), ['morning', 'after-closure'])
        self.restart_dispatch()
        self.restart_desk()
        self.assertEqual(self.preview('staff-map')['commands'], ['蓝'])
        self.assertEqual(self.preview()['commands'], ['青', '黄'])
        self.assertEqual(self.preview('after-closure')['commands'], ['白'])
        self.assertEqual(self.open_preview(preview)['status'], 'opened')
        self.assertEqual(self.play('init-play', first), played)
        self.assertEqual(self.next_cue()['positions'], ['U', 'V'])

    def test_init_conflict_preserves_occupied_id(self):
        user_map = map_document('morning', [('S', '蓝', 'A'), ('T', '蓝', 'B')])
        self.publish(user_map)
        with self.assertRaises(BusinessError) as caught:
            load_example_data(self.dispatch_db)
        self.assertEqual(caught.exception.body, {'error': 'sample_conflict', 'map_id': 'morning'})
        self.assertEqual(self.preview()['commands'], ['蓝'])
        self.assertEqual(self.preview('after-closure', status=404)['error'], 'map_not_found')

    def test_ambiguous_edge_rejects_entire_revision(self):
        old = example_maps()[0]
        self.publish(old)
        invalid = map_document('ambiguous', [('S', '蓝', 'U'), ('S', '蓝', 'A')])
        result = self.publish(invalid, status=400)
        self.assertEqual(result['error'], 'ambiguous_command')
        self.assertEqual(self.preview('ambiguous', status=404)['error'], 'map_not_found')
        self.open_preview(self.preview())
        self.assertEqual(self.next_cue()['cue']['command'], '青')

    def test_unknown_station_and_closed_passage(self):
        self.publish(example_maps()[0])
        invalid = map_document('unknown', [('S', '青', 'outside')])
        self.assertEqual(self.publish(invalid, status=400)['error'], 'unknown_station')
        self.assertEqual(self.preview('unknown', status=404)['error'], 'map_not_found')
        closed = map_document('closed', [('S', '青', 'U')])
        closed['closed_passages'] = [['S', 'U']]
        self.assertEqual(self.publish(closed, status=400)['error'], 'edge_crosses_closure')
        overwritten = map_document('morning', [('S', '白', 'A'), ('T', '白', 'B')])
        self.assertEqual(self.publish(overwritten, status=409)['error'], 'map_conflict')
        self.open_preview(self.preview())
        self.assertEqual(self.next_cue()['map_id'], 'morning')
