"""
tests/test_notifications.py — Mixtape

Regression tests for notification creation on song interactions.

These tests were written to catch Issue #4: rating a song did not notify
the song's original sharer, even though adding it to a playlist did.
"""

import pytest
from app import create_app, db
from models import User, Song
from services.notification_service import (
    rate_song,
    get_notifications,
)


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def seed(app):
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Neon City", artist="Synth Kids", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_a_song_notifies_the_sharer(app, seed):
    """A friend rating your shared song creates a notification for you."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        rater_id = seed["rater"].id
        song_id = seed["song"].id

        assert get_notifications(sharer_id) == []

        rate_song(rater_id, song_id, 5)

        notifs = get_notifications(sharer_id)
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"
        assert "rated your song" in notifs[0]["body"]


def test_rating_your_own_song_does_not_notify(app, seed):
    """Rating a song you shared yourself should not notify yourself."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        song_id = seed["song"].id

        rate_song(sharer_id, song_id, 4)

        assert get_notifications(sharer_id) == []


def test_updating_a_rating_still_notifies(app, seed):
    """Re-rating a shared song notifies the sharer of the new rating."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        rater_id = seed["rater"].id
        song_id = seed["song"].id

        rate_song(rater_id, song_id, 3)
        rate_song(rater_id, song_id, 5)

        notifs = get_notifications(sharer_id)
        assert all(n["type"] == "song_rated" for n in notifs)
        assert "5/5" in notifs[0]["body"]
