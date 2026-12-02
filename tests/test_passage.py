"""首令分组实到的台端与调度办理测试。"""
from tests.support import FieldTest, example_maps, map_document
from venue import url_path


def passage_maps():
    closure = map_document('passage-closure', [
        ('U', '黄', 'A'), ('V', '黄', 'B'), ('U', '绿', 'A'), ('T', '绿', 'B'),
    ], order=['黄', '绿'])
    no_tail = map_document('passage-no-tail', [('U', '黄', 'A')])
    for document in (closure, no_tail):
        document['closed_passages'] = [['T', 'V']]
    return closure, no_tail


class SplitFieldTest(FieldTest):
    def open_split(self, run_id='day', policy='on_broadcast', *, status=200):
        self.publish(example_maps()[0])
        preview = self.preview()
        return self.control('POST', '/runs',
                            {'run_id': run_id, 'preview_id': preview['preview_id'],
                             'split_first': True, 'policy': policy}, status=status)

    def first_broadcast(self, request_id='first-play'):
        cue = self.next_cue()['cue']
        return self.play(request_id, cue)

    def passage(self, run_id='day'):
        return self.work('GET', url_path('runs', run_id, 'passage'))

    def permit(self, request_id, grp, *, first='first-play', run_id='day', status=200):
        return self.work('POST', '/passage-permits',
                         {'run_id': run_id, 'request_id': request_id,
                          'first_broadcast_id': first, 'group': grp}, status=status)

    def arrive(self, request_id, grp, permit_id, station, *, first='first-play',
               run_id='day', status=200):
        return self.work('POST', '/passage-arrivals',
                         {'run_id': run_id, 'request_id': request_id,
                          'first_broadcast_id': first, 'group': grp,
                          'permit_id': permit_id, 'station': station}, status=status)


class OpeningEligibilityTests(SplitFieldTest):
    def test_split_first_opening_and_ineligibility(self):
        self.publish(example_maps()[0])
        preview = self.preview()
        opened = self.control('POST', '/runs',
                              {'run_id': 'day', 'preview_id': preview['preview_id'],
                               'split_first': True, 'policy': 'per_group'})
        self.assertEqual(opened['status'], 'opened')
        self.assertTrue(opened['split_first'])
        self.assertEqual(opened['policy'], 'per_group')
        # 已到集合点的组不具备分组首令资格
        assembled = self.preview(start=['A', 'B'])
        denied = self.control('POST', '/runs',
                              {'run_id': 'assembled', 'preview_id': assembled['preview_id'],
                               'split_first': True}, status=409)
        self.assertEqual(denied['error'], 'split_first_ineligible')
        # 同号改用另一模式冲突
        conflict = self.control('POST', '/runs',
                                {'run_id': 'day', 'preview_id': preview['preview_id']}, status=409)
        self.assertEqual(conflict['error'], 'run_conflict')
        # 无效口径
        bad = self.control('POST', '/runs',
                           {'run_id': 'other', 'preview_id': preview['preview_id'],
                            'split_first': True, 'policy': 'nope'}, status=400)
        self.assertEqual(bad['error'], 'invalid_fields')

    def test_missing_first_command_edge_is_ineligible(self):
        # 防守分支：首令在某组起步站没有边时，资格校验直接拒绝
        from broadcast.positions import GroupPositions
        from maps.closures import validate_passages
        from planning.route import RouteInput, RoutePlan
        from runs.admission import validate_split_preview
        from tests.support import example_maps
        from venue import BusinessError
        layout = validate_passages(example_maps()[0])
        route = RouteInput('morning', GroupPositions('S', 'T'), GroupPositions('A', 'B'))
        plan = RoutePlan(route, ('蓝',))
        with self.assertRaises(BusinessError) as caught:
            validate_split_preview(layout, type('Preview', (), {'plan': plan})())
        self.assertEqual(caught.exception.body['error'], 'split_first_ineligible')


class FirstBroadcastTests(SplitFieldTest):
    def test_first_broadcast_fixes_two_passages_without_moving(self):
        self.open_split()
        receipt = self.first_broadcast()
        event = receipt['event']
        self.assertEqual(event['before'], ['S', 'T'])
        self.assertEqual(event['after'], ['S', 'T'])
        self.assertEqual(event['map_id'], 'morning')
        self.assertEqual(event['passages'], {'甲': ['S', 'U'], '乙': ['T', 'V']})
        # 首令只播一次：同号同参复领同一原执
        pending_next = self.work('GET', url_path('runs', 'day', 'next'), status=202)
        self.assertIsNone(pending_next['cue'])
        replay = self.work('POST', '/broadcasts',
                           {'run_id': 'day', 'request_id': 'first-play',
                            'credential': receipt['credential']})
        self.assertEqual(replay, receipt)
        view = self.passage()
        self.assertEqual(view['positions'], ['S', 'T'])
        for grp in ('甲', '乙'):
            self.assertEqual(view['groups'][grp]['status'], 'permitted')
            self.assertIsNotNone(view['groups'][grp]['permit'])

    def test_per_group_starts_unpermitted(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        view = self.passage()
        self.assertEqual(view['policy'], 'per_group')
        for grp in ('甲', '乙'):
            self.assertEqual(view['groups'][grp]['status'], 'unpermitted')
            self.assertIsNone(view['groups'][grp]['permit'])


class OnBroadcastClosureTests(SplitFieldTest):
    def test_closure_waits_for_both_arrivals_then_tail_on_new_map(self):
        self.open_split()
        self.first_broadcast()
        view = self.passage()
        permits = {grp: view['groups'][grp]['permit'] for grp in ('甲', '乙')}
        closure, _ = passage_maps()
        self.publish(closure)
        pending = self.change('close-1', 'passage-closure', status=202)
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(self.passage()['change_request_id'], 'close-1')
        # 已发准行可复领
        self.assertEqual(self.permit('again-a', '甲'), permits['甲'])
        # 甲先到 U：仍待核，无续令
        self.arrive('arr-a', '甲', permits['甲']['permit_id'], 'U')
        self.assertEqual(self.change_status('close-1', status=202)['status'], 'pending')
        self.assertIsNone(self.passage()['cue'])
        # 乙持原准行实到 V 后启用「黄」
        self.arrive('arr-b', '乙', permits['乙']['permit_id'], 'V')
        confirmed = self.change_status('close-1')
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(confirmed['evidence']['commands'], ['黄'])
        self.assertEqual(confirmed['evidence']['positions'], ['U', 'V'])
        cue = self.next_cue()['cue']
        self.assertEqual(cue['command'], '黄')
        tail = self.play('tail-1')
        self.assertEqual(tail['event']['after'], ['A', 'B'])
        book = self.review(self.close()['review_id'])
        self.assertEqual(book['first_passage']['first_broadcast_id'], 'first-play')
        self.assertEqual(book['activation']['change_request_id'], 'close-1')
        self.assertEqual(book['activation']['map_id'], 'passage-closure')
        observed = [[e['command'], e['map_id'], e['after']] for e in book['events']]
        self.assertEqual(observed, [['青', 'morning', ['S', 'T']],
                                    ['黄', 'passage-closure', ['A', 'B']]])


class PerGroupClosureTests(SplitFieldTest):
    def test_unpermitted_group_cancelled_and_routed_green(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        closure, _ = passage_maps()
        self.publish(closure)
        permit_a = self.permit('p-a', '甲')
        self.change('close-1', 'passage-closure', status=202)
        # 受封边 T→V 上不得新发准行
        self.permit('p-b', '乙', status=409)
        # 甲实到 U 后满足条件：乙未准行且受封，取消旧腿，按「绿」续
        self.arrive('arr-a', '甲', permit_a['permit_id'], 'U')
        confirmed = self.change_status('close-1')
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(confirmed['evidence']['commands'], ['绿'])
        view = self.passage()
        self.assertEqual(view['groups']['乙']['status'], 'cancelled')
        self.assertEqual(view['groups']['乙']['cancelled_by'], 'close-1')
        self.assertEqual(view['positions'], ['U', 'T'])
        tail = self.play('tail-1')
        self.assertEqual(tail['event']['after'], ['A', 'B'])
        book = self.review(self.close()['review_id'])
        self.assertEqual(book['events'][1]['command'], '绿')
        self.assertEqual(book['activation']['tail_commands'], ['绿'])

    def test_no_common_tail_rejects_and_restores_qualification(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        _, no_tail = passage_maps()
        self.publish(no_tail)
        # 甲准行并实到 U；乙未准行且其原边 T→V 在候选闭廊中，启用条件齐备
        permit_a = self.permit('p-a', '甲')
        self.arrive('arr-a', '甲', permit_a['permit_id'], 'U')
        rejected = self.change('nt-1', 'passage-no-tail', status=422)
        self.assertEqual(rejected['status'], 'rejected')
        self.assertEqual(rejected['error'], 'no_common_route')
        self.assertEqual(rejected['last_confirmed_map_id'], 'morning')
        # 查单得到同一拒绝结局
        self.assertEqual(self.change_status('nt-1', status=422), rejected)
        # 未领旧腿恢复资格：乙仍可领准行
        permit_b = self.permit('p-b', '乙')
        self.assertIsNone(self.passage()['change_request_id'])
        # 已成立的原执可复领
        self.assertEqual(self.permit('p-a', '甲'), permit_a)
        self.arrive('arr-b', '乙', permit_b['permit_id'], 'V')
        self.assertEqual(self.next_cue()['cue']['command'], '黄')
        self.play('tail')
        book = self.review(self.close()['review_id'])
        self.assertIsNone(book['activation'])


class ArrivalValidationTests(SplitFieldTest):
    def test_permit_and_arrival_conflicts(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        permit_a = self.permit('p-a', '甲')
        # 未知准行原执 404
        self.arrive('x2', '甲', 'missing', 'U', status=404)
        # 串用别组准行（乙自身尚未准行）
        self.arrive('x3', '乙', permit_a['permit_id'], 'V', status=409)
        # 报错目的站
        self.arrive('x4', '甲', permit_a['permit_id'], 'V', status=409)
        # 首令号不符
        bad = self.work('POST', '/passage-arrivals',
                        {'run_id': 'day', 'request_id': 'x5', 'first_broadcast_id': 'wrong',
                         'group': '甲', 'permit_id': permit_a['permit_id'], 'station': 'U'},
                        status=409)
        self.assertEqual(bad['error'], 'first_broadcast_mismatch')
        # 每组首次有效实到只记一次
        self.arrive('ok', '甲', permit_a['permit_id'], 'U')
        again = self.arrive('ok2', '甲', permit_a['permit_id'], 'U', status=409)
        self.assertEqual(again['error'], 'group_arrived')
        # 同号同参复领
        self.assertEqual(self.arrive('ok', '甲', permit_a['permit_id'], 'U'),
                         self.arrive('ok', '甲', permit_a['permit_id'], 'U'))

    def test_closure_must_close_original_passage(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        # 有共同尾路（U、V 听黄到集合点），但闭廊不含任何首令原边（S→U、T→V）
        unrelated = map_document('unrelated', [('U', '黄', 'A'), ('V', '黄', 'B')])
        # 闭廊 S→X：X 是图内站点，闭廊不与任何首令原边重合，也无边穿过
        unrelated['closed_passages'] = [['S', 'X']]
        self.publish(unrelated)
        denied = self.change('bad-closure', 'unrelated', status=409)
        self.assertEqual(denied['error'], 'closure_missed_passage')
        # 窗口内只受理一笔
        closure, _ = passage_maps()
        self.publish(closure)
        self.change('close-1', 'passage-closure', status=202)
        second = self.change('close-2', 'passage-closure', status=409)
        self.assertEqual(second['error'], 'closure_already_requested')


class CloseAndReplayTests(SplitFieldTest):
    def test_early_close_pending_then_formal_book(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        early = self.close('early', status=202)
        self.assertEqual(early['status'], 'pending')
        for grp, station in (('甲', 'U'), ('乙', 'V')):
            permit = self.permit('p-' + grp, grp)
            self.arrive('a-' + grp, grp, permit['permit_id'], station)
        self.play('tail')
        sealed = self.close('early')
        self.assertIn('review_id', sealed)
        # 同号复领
        self.assertEqual(self.close('early'), sealed)

    def test_arrival_replay_after_desk_restart(self):
        self.open_split(policy='per_group')
        self.first_broadcast()
        permit = self.permit('p-a', '甲')
        body = {'run_id': 'day', 'request_id': 'arr-a', 'first_broadcast_id': 'first-play',
                'group': '甲', 'permit_id': permit['permit_id'], 'station': 'U'}
        first = self.work('POST', '/passage-arrivals', body)
        self.restart_desk()
        self.assertEqual(self.work('POST', '/passage-arrivals', body), first)
        self.assertEqual(self.permit('p-a', '甲'), permit)
