from concurrent.futures import ThreadPoolExecutor

from tests.support import FieldTest, example_maps


class BroadcastTests(FieldTest):
    def test_original_receipt_and_conflict(self):
        self.opening()
        cue = self.next_cue()['cue']
        first = self.play('play-1', cue)
        self.assertEqual(first['event']['sequence'], 1)
        self.assertEqual(first['event']['before'], ['S', 'T'])
        self.assertEqual(first['event']['after'], ['U', 'V'])
        self.assertEqual(first['event']['command'], '青')
        self.assertEqual(self.play('play-1', cue), first)
        next_cue = self.next_cue()['cue']
        self.assertEqual(next_cue['sequence'], 2)
        self.assertEqual(self.play('play-1', next_cue, status=409)['error'], 'request_conflict')
        self.assertEqual(self.snapshot()['events'], [first['event']])

    def test_original_after_change(self):
        self.opening()
        cue = self.next_cue()['cue']
        first = self.play('original', cue)
        self.publish(example_maps()[1])
        self.assertEqual(self.change()['status'], 'confirmed')
        self.restart_desk()
        self.assertEqual(self.play('original', cue), first)
        next_cue = self.next_cue()['cue']
        self.assertEqual(next_cue['command'], '黄')
        self.assertEqual(self.play('original', next_cue, status=409)['error'], 'request_conflict')
        self.assertEqual(self.snapshot()['events'], [first['event']])

    def test_concurrent_same_request_returns_single_event(self):
        self.opening()
        cue = self.next_cue()['cue']
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(self.play, 'shared', cue)
            second = workers.submit(self.play, 'shared', cue)
            receipt = first.result()
            self.assertEqual(second.result(), receipt)
        self.assertEqual(self.snapshot()['events'], [receipt['event']])
        self.assertEqual(self.next_cue()['cue']['sequence'], 2)
