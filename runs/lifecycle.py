from review.archive import find_review_for_run, store_review
from review.seal import seal_review
from runs.assembly import check_assembly
from runs.session import bind_close_request, read_session, record_close
from venue import BusinessError, LinkUnavailable, transaction


def close_run(db, desk, run_id, request_id):
    with transaction(db):
        session = read_session(db, run_id)
        if session.status == 'opening':
            raise BusinessError(409, 'run_not_open', run_id=run_id)
        bind_close_request(db, request_id, run_id)
        original = find_review_for_run(db, run_id)
        if original is not None:
            return {'run_id': run_id, 'review_id': original['review_id']}
    try:
        snapshot = desk.close_snapshot(run_id)
    except LinkUnavailable as exc:
        raise BusinessError(503, 'desk_unavailable', run_id=run_id) from exc
    first_passage = snapshot.get('first_passage')
    if session.split_first and first_passage is not None:
        groups = first_passage['groups']
        unfinished = [grp for grp, item in groups.items()
                      if item['status'] not in ('arrived', 'cancelled')]
        if unfinished:
            return {'run_id': run_id, 'status': 'pending'}
    with transaction(db):
        session = read_session(db, run_id)
        original = find_review_for_run(db, run_id)
        if original is not None:
            return {'run_id': run_id, 'review_id': original['review_id']}
        assembly = check_assembly(session, snapshot)
        review = seal_review(db, session, snapshot, assembly)
        store_review(db, review)
        record_close(db, run_id, review.review_id)
        return {'run_id': run_id, 'review_id': review.review_id}
