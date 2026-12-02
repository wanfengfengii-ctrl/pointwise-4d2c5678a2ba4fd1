from maps.revisions import read_revision
from planning.previews import read_openable_preview
from runs.session import mark_opened, prepare_session, read_session
from venue import BusinessError, LinkUnavailable, transaction


def open_run(db, desk, run_id, preview_id):
    with transaction(db):
        try:
            session = read_session(db, run_id)
        except BusinessError as exc:
            if exc.status != 404:
                raise
            session = prepare_session(db, run_id, read_openable_preview(db, preview_id))
        if session.preview_id != preview_id:
            raise BusinessError(409, 'run_conflict', run_id=run_id)
    return resume_opening(db, desk, session)


def resume_opening(db, desk, session):
    preview = read_openable_preview(db, session.preview_id)
    opening = {'run_id': session.run_id, **preview.data()}
    if session.status == 'opening':
        layout = read_revision(db, session.initial_map_id)
        try:
            evidence = desk.opening({**opening, 'map': layout.data()})
        except LinkUnavailable:
            evidence = None
        if evidence == opening:
            with transaction(db):
                mark_opened(db, session.run_id)
        session = read_session(db, session.run_id)
    status = 'pending' if session.status == 'opening' else 'opened'
    return {**opening, 'status': status}
