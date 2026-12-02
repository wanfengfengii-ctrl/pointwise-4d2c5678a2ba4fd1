from tests.support import FieldTest, example_maps, map_document


class ReviewTests(FieldTest):
    def test_one_group_waits_and_close_rejects_early(self):
        layout = map_document('wait', [('S', '青', 'A'), ('T', '青', 'V'), ('V', '黄', 'B')])
        self.publish(layout)
        self.open_preview(self.preview('wait'))
        first = self.play('first')['event']
        self.assertEqual(first['after'], ['A', 'V'])
        refused = self.close('early', status=409)
        self.assertEqual(refused, {'error': 'groups_not_assembled', 'outstanding': ['乙']})
        self.assertEqual(self.review('review-day', status=404)['error'], 'review_not_found')
        final = self.play('last')['event']
        self.assertEqual(final['before'], ['A', 'V'])
        self.assertEqual(final['after'], ['A', 'B'])
        closed = self.close('early')
        self.assertEqual(self.close('next-close'), closed)
        review = self.review(closed['review_id'])
        self.assertEqual(review['events'], [first, final])

    def test_empty_close(self):
        self.publish(example_maps()[0])
        preview = self.preview(start=['A', 'B'])
        self.open_preview(preview)
        self.assertIsNone(self.next_cue()['cue'])
        result = self.close()
        book = self.review(result['review_id'])
        self.assertEqual(book['start'], ['A', 'B'])
        self.assertEqual(book['finish'], ['A', 'B'])
        self.assertEqual(book['events'], [])
        self.assertEqual(book['preview_id'], preview['preview_id'])

    def test_ordered_provenance_across_restarts(self):
        self.opening()
        first = self.play('first')['event']
        self.publish(example_maps()[1])
        self.change()
        second = self.play('last')['event']
        closed = self.close()
        book = self.review(closed['review_id'])
        self.assertEqual(book['events'], [first, second])
        self.assertEqual([(item['sequence'], item['map_id'], item['after']) for item in book['events']],
                         [(1, 'morning', ['U', 'V']), (2, 'after-closure', ['A', 'B'])])
        self.publish(map_document('evening', [('S', '蓝', 'A'), ('T', '蓝', 'B')]))
        self.restart_desk()
        self.restart_dispatch()
        self.assertEqual(self.close(), closed)
        self.assertEqual(self.review(closed['review_id']), book)
        self.assertEqual(self.change('after-close', 'evening', status=409)['error'], 'run_not_open')
