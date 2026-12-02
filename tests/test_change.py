from tests.support import FieldTest, emit_scenario, example_maps, map_document


class ChangeTests(FieldTest):
    def test_original_rejection(self):
        self.opening()
        candidate = map_document('split', [('S', '蓝', 'A'), ('T', '黄', 'B')])
        self.publish(candidate)
        rejected = self.change('split-change', 'split', status=422)
        self.assertEqual(rejected['status'], 'rejected')
        self.assertEqual(rejected['error'], 'no_common_route')
        self.assertEqual(rejected['last_confirmed_map_id'], 'morning')
        self.assertEqual(rejected['evidence']['positions'], ['S', 'T'])
        self.assertEqual(rejected['evidence']['sequence'], 0)
        self.assertEqual(self.change_status('split-change'), rejected)
        self.assertEqual(self.change('split-change', 'split', status=422), rejected)
        self.assertEqual(self.change_status('unknown', status=404)['error'], 'change_not_found')
        events = [self.play('first')['event'], self.play('last')['event']]
        self.assertEqual([(row['command'], row['map_id']) for row in events], [('青', 'morning'), ('黄', 'morning')])
        self.assertEqual(events[-1]['after'], ['A', 'B'])
        actual = {'commands': [row['command'] for row in events], 'finish': events[-1]['after']}
        expected = {'commands': ['青', '黄'], 'finish': ['A', 'B']}
        emit_scenario('V4.original_rejection', candidate, 'rejected', rejected['status'], expected, actual,
                      ['planning/changes.py', 'planning/reachability.py', 'broadcast/activation.py'],
                      '蓝只能动甲，黄只能动乙，原晨图仍能依次播青和黄')

    def test_change_first_rejects_unplayed_cue(self):
        self.opening()
        old_cue = self.next_cue()['cue']
        self.publish(example_maps()[1])
        result = self.change()
        self.assertEqual(result['evidence']['positions'], ['S', 'T'])
        self.assertEqual(result['evidence']['sequence'], 0)
        self.assertEqual(result['evidence']['commands'], ['白'])
        stale = self.play('held', old_cue, status=409)
        self.assertEqual(stale['error'], 'stale_cue')
        self.assertEqual(self.play('held', old_cue, status=409), stale)
        self.assertEqual(self.snapshot()['events'], [])
        event = self.play('new')['event']
        self.assertEqual((event['command'], event['sequence'], event['map_id']), ('白', 1, 'after-closure'))
        self.assertEqual(event['after'], ['A', 'B'])

    def test_progress_first(self):
        self.opening()
        candidate = example_maps()[1]
        self.publish(candidate)
        with self.held_change() as response:
            self.assertEqual(self.link.offered['basis']['positions'], ['S', 'T'])
            self.assertEqual(self.link.offered['commands'], ['白'])
            first = self.play('first')['event']
            self.assertEqual(first['after'], ['U', 'V'])
            self.link.release.set()
            confirmed = response.result(timeout=8)
        evidence = confirmed['evidence']
        self.assertEqual(evidence['positions'], ['U', 'V'])
        self.assertEqual(evidence['sequence'], 1)
        self.assertEqual(evidence['commands'], ['黄'])
        second = self.play('last')['event']
        self.assertEqual(self.snapshot()['events'], [first, second])
        actual = [[row['command'], row['map_id']] for row in (first, second)]
        expected = [['青', 'morning'], ['黄', 'after-closure']]
        self.assertEqual(actual, expected)
        emit_scenario('V6.progress_first', {'offered': self.link.offered, 'actual_first': first},
                      ['黄'], evidence['commands'], expected, actual,
                      ['planning/changes.py', 'broadcast/activation.py', 'broadcast/playback.py'],
                      '旧青先到 U、V，新图从这两点只允许黄，白仅从 S、T 可播')

    def test_original_evidence_after_lost_reply_and_restart(self):
        self.opening()
        first = self.play('first')['event']
        self.publish(example_maps()[1])
        self.link.drop_activation_response = True
        pending = self.change(status=202)
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(pending['last_confirmed_map_id'], 'morning')
        self.assertEqual(self.change_status(status=202), pending)
        self.assertEqual(self.link.committed[0], 200)
        self.dispatch.stop()
        self.restart_desk()
        cue = self.next_cue()['cue']
        self.assertEqual((cue['sequence'], cue['command']), (2, '黄'))
        second = self.play('offline', cue)['event']
        self.assertEqual(second['after'], ['A', 'B'])
        self.assertIsNone(self.next_cue()['cue'])
        self.start_dispatch()
        self.assertEqual(self.change_status(status=202), pending)
        self.link.partitioned = False
        confirmed = self.change_status()
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(confirmed['last_confirmed_map_id'], 'after-closure')
        expected = {'request_id': 'change-1', 'run_id': 'day', 'map_id': 'after-closure',
                    'status': 'activated', 'positions': ['U', 'V'], 'sequence': 1,
                    'generation': 2, 'commands': ['黄'], 'error': None}
        self.assertEqual(confirmed['evidence'], expected)
        self.assertEqual(confirmed['evidence'], self.link.committed[1])
        self.assertEqual(self.change(), confirmed)
        self.assertEqual(self.change(map_id='morning', status=409)['error'], 'request_conflict')
        book = self.review(self.close()['review_id'])
        self.assertEqual(book['events'], [first, second])
        self.assertEqual(book['finish'], ['A', 'B'])

    def test_precommit_outage_resumes_same_request(self):
        self.opening()
        self.publish(example_maps()[1])
        self.link.partitioned = True
        pending = self.change(status=202)
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(self.next_cue()['cue']['command'], '青')
        self.restart_dispatch()
        self.link.partitioned = False
        self.assertEqual(self.change_status(status=202), pending)
        confirmed = self.change()
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(self.play('after-retry')['event']['command'], '白')

    def test_missing_actual_change_station_retains_route(self):
        self.opening()
        self.play('first')
        candidate = map_document('missing-stop', [('S', '白', 'A'), ('T', '白', 'B')])
        candidate['stations'].remove('V')
        self.publish(candidate)
        rejected = self.change('missing', 'missing-stop', status=422)
        self.assertEqual(rejected['error'], 'change_station_missing')
        self.assertEqual(rejected['evidence']['positions'], ['U', 'V'])
        self.assertEqual(self.play('last')['event']['map_id'], 'morning')
