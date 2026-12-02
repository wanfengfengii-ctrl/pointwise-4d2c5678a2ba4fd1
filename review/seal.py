from dataclasses import dataclass

from review.timeline import ReviewTimeline, build_review_timeline
from venue import BusinessError


@dataclass(frozen=True)
class SealedReview:
    review_id: str
    run_id: str
    preview_id: str
    initial_map_id: str
    timeline: ReviewTimeline

    def data(self):
        return {'review_id': self.review_id, 'run_id': self.run_id, 'preview_id': self.preview_id,
                'initial_map_id': self.initial_map_id, 'start': self.timeline.start.data(),
                'finish': self.timeline.finish.data(), 'events': list(self.timeline.events)}


def seal_review(db, session, snapshot, assembly):
    if not assembly.ready:
        raise BusinessError(409, 'groups_not_assembled', outstanding=list(assembly.outstanding))
    timeline = build_review_timeline(db, session, snapshot, assembly.positions)
    return SealedReview('review-' + session.run_id, session.run_id, session.preview_id,
                        session.initial_map_id, timeline)
