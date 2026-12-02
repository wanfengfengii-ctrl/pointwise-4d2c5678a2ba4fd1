import json

from venue import packed


def initialize_review_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS reviews (
        review_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL UNIQUE REFERENCES sessions(run_id),
        document TEXT NOT NULL
    )''')


def store_review(db, review):
    db.execute('INSERT INTO reviews VALUES (?, ?, ?)',
               (review.review_id, review.run_id, packed(review.data())))


def load_review(db, review_id):
    row = db.execute('SELECT document FROM reviews WHERE review_id = ?', (review_id,)).fetchone()
    return None if row is None else json.loads(row['document'])


def find_review_for_run(db, run_id):
    row = db.execute('SELECT document FROM reviews WHERE run_id = ?', (run_id,)).fetchone()
    return None if row is None else json.loads(row['document'])
