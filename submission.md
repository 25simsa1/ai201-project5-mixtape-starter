# Project 5 — Mixtape Bug Hunt — Submission

## AI usage

I used an AI assistant (Claude) throughout this project, mostly as a navigation and reasoning partner rather than a code generator. Concretely, here is where it helped and where I had to verify things myself.

- **Orientation.** I had the assistant read `models.py` and each service file and summarize what each module was responsible for, so I could build the codebase map faster than reading cold. I checked every summary against the actual code before trusting it.
- **Tracing call chains.** I asked it to trace, for example, how a rating request flows from `routes/songs.py` into `notification_service.rate_song()`, and how a playlist view flows into `playlist_service.get_playlist_songs()`. This matched what I found reading the routes.
- **Reproduction.** The assistant helped me write small scripts that call the service functions directly against the seeded database, which was faster than firing HTTP requests. I read every result and confirmed the numbers myself.
- **Where it was wrong or incomplete.** For Issue #3 the assistant first assumed the duplicate would show up directly in `search_songs()` output. When I actually ran it, the service returned no duplicates, because SQLAlchemy 2.0's legacy `Query` de-duplicates entities by primary key. I had to dig further and prove the row fan-out at the raw-SQL level to show the defect is real. The AI's initial diagnosis pointed at the right line but was wrong about how the bug surfaces.
- **Datetime semantics.** I asked it to confirm the difference between `datetime.weekday()` and `isoweekday()` after I had already narrowed Issue #1 to the `!= 6` comparison. That was a targeted question, not a "find the bug for me" question.

Every fix below I read, reproduced, and re-verified myself. The AI accelerated navigation and hypothesis forming; it did not decide the fixes.

---

## Codebase map

Mixtape is a Flask app for sharing songs, building collaborative playlists, and tracking listening streaks. It uses the app-factory pattern and a thin-routes / fat-services layout.

### Main files and their roles

- **`app.py`** defines `create_app()`, a Flask application factory. It sets up SQLAlchemy, registers four blueprints under URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. The app must be started with `FLASK_APP=app:create_app flask run`, not `python app.py`, to avoid a double-import of the `db` object.
- **`models.py`** defines the SQLAlchemy models. There are 6 entity models (`User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification`) plus three association tables (`friendships`, `song_tags`, `playlist_entries`). Notable design points:
  - `playlist_entries` is a join table that carries an explicit `position` integer, so songs in a playlist have an ordered position, not just insertion order.
  - `friendships` is a self-referential many-to-many on `User`, stored bidirectionally (the seed inserts both directions).
  - `Rating` has a unique constraint on `(user_id, song_id)`, so a user has at most one rating per song.
- **`routes/`** holds four blueprints. Every route does only input parsing and JSON response formatting, then delegates immediately to a service function. No business logic lives in routes.
  - `songs.py` — `/search`, `/<id>` detail, `/<id>/rate`, `/<id>/listen`.
  - `playlists.py` — create, detail, list songs, add song.
  - `users.py` — profile, streak, notifications, mark-read.
  - `feed.py` — listening-now and activity feeds.
- **`services/`** holds the business logic, and this is where all five bugs live.
  - `streak_service.py` — records listening events and maintains `User.listening_streak`.
  - `feed_service.py` — builds the "Friends Listening Now" feed and the activity feed.
  - `search_service.py` — song search by title or artist.
  - `notification_service.py` — creating and reading notifications, plus `add_to_playlist` and `rate_song`.
  - `playlist_service.py` — playlist creation and ordered song retrieval.
- **`seed_data.py`** drops and recreates the DB and populates 5 users with friendships, 25 songs with 0 / 1 / 3-tag variants, 3 playlists, listening events (some within the last 30 minutes, some hours-to-days old), existing streaks, and one working playlist-add notification. The tag-count variety and the recent-vs-old event split are deliberately shaped to expose specific bugs.
- **`tests/`** has pytest suites for streaks, search, and playlists, each using an in-memory SQLite DB.

### Data flow — a friend adds your song to a playlist and you get notified

1. `POST /playlists/<playlist_id>/songs` with `song_id` and `added_by` hits `add_song()` in `routes/playlists.py`.
2. The route parses the body and calls `notification_service.add_to_playlist(playlist_id, song_id, added_by)`.
3. `add_to_playlist` loads the song, the adder, and the playlist, appends the song to `playlist.songs` if not already present, and commits.
4. If the adder is not the original sharer (`song.shared_by != added_by_user_id`), it calls `create_notification()` with type `song_added_to_playlist`, addressed to `song.shared_by`.
5. Later, `GET /users/<user_id>/notifications` calls `get_notifications()` and returns the stored notifications newest-first.

This is the working notification path. Issue #4 is that the parallel action, rating a song, never runs step 4.

### Data flow — viewing a playlist's songs

1. `GET /playlists/<playlist_id>/songs` hits `get_songs()` in `routes/playlists.py`.
2. It calls `playlist_service.get_playlist_songs(playlist_id)`.
3. That joins `Song` to `playlist_entries`, filters to the playlist, orders by `playlist_entries.position` ascending, and returns the song dicts.

### Patterns I noticed

- Thin routes, fat services. Routes never touch the DB directly except the trivial user lookup in `users.py`. All logic and all bugs are in `services/`.
- Services raise `ValueError` for not-found cases and routes translate that into a 404 or 400. This is consistent across every service.
- The seed data is bug-aware. It creates songs with exactly 0, 1, and 3 tags, and it splits listening events into a 30-minute-recent group and an hours-old group, which lines up directly with the search-duplicate and feed-recency issues.

---

## Which bugs I fixed

I fixed all five issues. Bugs #1, #4, and #5 are my three required fixes; #2 and #3 are the two stretch fixes. Each fix is its own commit on `bugfix/mixtape` and each has a root cause analysis below.

Reproduction tooling. Bugs #1, #3, and #5 already had failing (or latent) coverage in the provided test suite. For the two areas with no coverage, the feed and notifications, I wrote new regression tests (`tests/test_feed.py`, `tests/test_notifications.py`).

---

## Root cause analyses

<!-- RCA-ANCHOR -->
