import json
import unittest

from tests.support import EXAMPLES, FieldTest, emit_scenario, example_maps


class DayTests(FieldTest):
    def test_workday(self):
        requests = json.loads((EXAMPLES / 'requests.json').read_text(encoding='utf-8'))
        morning, revised = example_maps()
        self.publish(morning)
        preview = self.control('POST', '/previews', requests['preview'])
        self.assertEqual(preview['commands'], ['青', '黄'])
        opening = {**requests['opening'], 'preview_id': preview['preview_id']}
        self.assertEqual(self.control('POST', '/runs', opening)['status'], 'opened')
        first = requests['first_playback']
        self.assertEqual(self.next_cue()['cue'], first['credential'])
        self.work('POST', '/broadcasts', first)
        self.publish(revised)
        result = self.control('POST', '/changes', requests['change'])
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(result['evidence']['positions'], ['U', 'V'])
        self.assertEqual(result['evidence']['commands'], ['黄'])
        last = requests['second_playback']
        self.assertEqual(self.next_cue()['cue'], last['credential'])
        self.work('POST', '/broadcasts', last)
        self.assertIsNone(self.next_cue()['cue'])
        closed = self.control('POST', '/runs/day/close', requests['close'])
        book = self.review(closed['review_id'])
        actual = {'events': [[row['sequence'], row['command'], row['map_id'], row['after']]
                             for row in book['events']], 'finish': book['finish']}
        expected = {'events': [[1, '青', 'morning', ['U', 'V']],
                               [2, '黄', 'after-closure', ['A', 'B']]], 'finish': ['A', 'B']}
        self.assertEqual(actual, expected)
        self.restart_dispatch()
        self.assertEqual(self.review(closed['review_id']), book)
        emit_scenario('V8', {'maps': [morning, revised], 'preview': requests['preview']},
                      ['黄'], result['evidence']['commands'], expected, actual,
                      ['planning/changes.py', 'broadcast/activation.py', 'broadcast/journal.py',
                       'review/timeline.py', 'review/provenance.py', 'review/archive.py'],
                      '按图逐步手算 S、T 经晨图青到 U、V，再经改线图黄到 A、B，按出声顺序归版')


if __name__ == '__main__':
    unittest.main()
