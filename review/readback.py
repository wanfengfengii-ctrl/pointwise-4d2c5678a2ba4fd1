from review.archive import load_review
from venue import BusinessError


class ReviewNotFound(BusinessError):
    def __init__(self, review_id):
        super().__init__(404, 'review_not_found', review_id=review_id)


def read_review(db, review_id):
    document = load_review(db, review_id)
    if document is None:
        raise ReviewNotFound(review_id)
    return document
