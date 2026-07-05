"""
tests/test_feed.py — Mixtape

Regression tests for the "Friends Listening Now" feed.

These tests were written to catch Issue #2: the feed used a 24-hour window,
so a friend who listened many hours ago (yesterday) still showed up as
"listening now". The feed should only include genuinely recent activity.
"""

import pytest
from datetime import datetime, timedelta, timezone
from app import create_app, db
from models import User, Song, ListeningEvent, friendships
from services.feed_service import get_friends_listening_now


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
        me = User(username="me", email="me@example.com")
        recent_friend = User(username="recent", email="recent@example.com")
        stale_friend = User(username="stale", email="stale@example.com")
        db.session.add_all([me, recent_friend, stale_friend])
        db.session.flush()

        for other in (recent_friend, stale_friend):
            db.session.execute(friendships.insert().values(user_id=me.id, friend_id=other.id))
            db.session.execute(friendships.insert().values(user_id=other.id, friend_id=me.id))

        song = Song(title="Neon City", artist="Synth Kids", shared_by=me.id)
        db.session.add(song)
        db.session.flush()

        now = datetime.now(timezone.utc)
        # recent_friend listened 10 minutes ago -> inside the window
        db.session.add(ListeningEvent(user_id=recent_friend.id, song_id=song.id,
                                      listened_at=now - timedelta(minutes=10)))
        # stale_friend listened 20 hours ago -> yesterday, outside the window
        db.session.add(ListeningEvent(user_id=stale_friend.id, song_id=song.id,
                                      listened_at=now - timedelta(hours=20)))
        db.session.commit()
        yield {"me": me}


def test_recent_friend_appears(app, seed):
    """A friend who listened minutes ago appears in listening-now."""
    with app.app_context():
        feed = get_friends_listening_now(seed["me"].id)
        names = [f["friend"]["username"] for f in feed]
        assert "recent" in names


def test_stale_friend_excluded(app, seed):
    """A friend who last listened 20 hours ago is not 'listening now'."""
    with app.app_context():
        feed = get_friends_listening_now(seed["me"].id)
        names = [f["friend"]["username"] for f in feed]
        assert "stale" not in names
