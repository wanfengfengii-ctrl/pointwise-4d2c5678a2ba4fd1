from maps.edges import destination_for
from maps.revisions import read_revision
from planning.previews import read_openable_preview
from runs.session import mark_opened, prepare_session, read_session
from venue import BusinessError, LinkUnavailable, transaction

GROUPS = ('甲', '乙')


def validate_split_preview(layout, preview):
    route = preview.plan.route
    if not preview.plan.commands:
        raise BusinessError(409, 'split_first_ineligible')
    command = preview.plan.commands[0]
    for grp, station, target in zip(GROUPS, route.start.data(), route.targets.data()):
        if station == target:
            raise BusinessError(409, 'split_first_ineligible', group=grp)
        if destination_for(layout.edges, station, command) is None:
            raise BusinessError(409, 'split_first_ineligible', group=grp)


def open_run(db, desk, run_id, preview_id, *, split_first=False, policy=None):
    with transaction(db):
        try:
            session = read_session(db, run_id)
        except BusinessError as exc:
            if exc.status != 404:
                raise
            preview = read_openable_preview(db, preview_id)
            if split_first:
                validate_split_preview(read_revision(db, preview.plan.route.map_id), preview)
            session = prepare_session(db, run_id, preview, split_first=split_first, policy=policy)
        if session.preview_id != preview_id or session.split_first != split_first:
            raise BusinessError(409, 'run_conflict', run_id=run_id)
    return resume_opening(db, desk, session)


def resume_opening(db, desk, session):
    preview = read_openable_preview(db, session.preview_id)
    opening = {'run_id': session.run_id, **preview.data()}
    if session.split_first:
        opening['split_first'] = True
        opening['policy'] = session.policy
    if session.status == 'opening':
        layout = read_revision(db, session.initial_map_id)
        try:
            evidence = desk.opening({**opening, 'map': layout.data()})
        except LinkUnavailable:
            evidence = None
        if evidence is not None and opening.get('run_id') == evidence.get('run_id') \
                and opening.get('preview_id') == evidence.get('preview_id') \
                and opening.get('commands') == evidence.get('commands') \
                and opening.get('start') == evidence.get('start') \
                and opening.get('targets') == evidence.get('targets') \
                and opening.get('map_id') == evidence.get('map_id'):
            with transaction(db):
                mark_opened(db, session.run_id)
        session = read_session(db, session.run_id)
    status = 'pending' if session.status == 'opening' else 'opened'
    return {**opening, 'status': status}
