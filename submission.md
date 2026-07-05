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

### Issue #1 — My listening streak keeps resetting

**How I reproduced it.** The provided test `tests/test_streaks.py::test_streak_increments_on_sunday` sets a listen on Saturday 2024-06-15 then Sunday 2024-06-16 and asserts the streak becomes 2. Running `pytest tests/test_streaks.py` showed it failing with `assert 1 == 2`, so a Saturday-to-Sunday consecutive listen was resetting the streak to 1 instead of incrementing. That is the exact "streak keeps resetting" symptom.

**How I found the root cause.** The affected file was named in the README, so I opened `services/streak_service.py` and read `update_listening_streak`. The increment branch was `elif days_since_last == 1 and today.weekday() != 6:`. The `!= 6` jumped out because nothing in the docstring mentions weeks or weekends, yet 6 is exactly Sunday under `datetime.weekday()`. That was the moment I was confident, the condition silently excludes one specific weekday for no documented reason.

**The root cause.** Python's `datetime.weekday()` returns 6 for Sunday (Monday is 0). The increment branch required `days_since_last == 1 and today.weekday() != 6`. So on any Sunday, a normal consecutive-day listen failed the `elif` and fell through to the `else`, which resets the streak to 1. A user listening every day would lose their streak every Sunday night. There was no legitimate reason to treat Sunday differently; the streak rule is simply "increment on consecutive calendar days."

**My fix and side-effect check.** I removed the `and today.weekday() != 6` clause, leaving `elif days_since_last == 1:`. To confirm I did not break the boundary in the other direction, I checked that `test_streak_resets_after_skipped_day` (Monday then Wednesday, a real gap) still resets to 1, and `test_streak_does_not_double_count_same_day` still holds at 1. All 5 streak tests pass. The same-day and skipped-day branches are untouched, so only the incorrectly excluded Sunday case changed.

### Issue #5 — The last song in a playlist never shows up

**How I reproduced it.** The provided test `tests/test_playlists.py::test_playlist_returns_all_songs` seeds a 5-song playlist and asserts `len(get_playlist_songs(...)) == 5`. It failed at `assert 4 == 5`, and `test_playlist_returns_songs_in_order` failed because the returned title list stopped at "Track 4". So the playlist consistently returned one fewer song than it held, and the missing one was always the last by position.

**How I found the root cause.** I opened `services/playlist_service.py` and read `get_playlist_songs`. The query itself was correct, it joins `playlist_entries`, filters by playlist, and orders by `position` ascending. The defect was on the return line: `return [song.to_dict() for song in songs[:-1]]`. The `[:-1]` slice drops the final element of an already-correct ordered list. The docstring even says "This function returns all songs in the playlist," which directly contradicts the slice.

**The root cause.** `songs[:-1]` returns every element except the last. Because the query orders by ascending position, the dropped element is always the highest-position (last) song. So a full and correctly ordered result set was truncated by one at the very end before being returned.

**My fix and side-effect check.** I changed the return to `return [song.to_dict() for song in songs]`, removing the slice. I verified the order test now returns all five titles in position order, and that `test_empty_playlist_returns_empty_list` still passes, an empty list sliced or not is still empty, but I confirmed the empty case explicitly since `[:-1]` on an empty list is harmless and I wanted to be sure removing it did not change that boundary. All 3 playlist tests pass.

### Issue #4 — I got notified when a friend added my song to a playlist but not when they rated it

**How I reproduced it.** Working directly against the seeded database, I picked a sharer (simone) and had another user (darius) rate one of simone's songs through `rate_song`. I counted simone's notifications with `get_notifications` before and after. Before was 0 and after was still 0, so rating produced no notification. For contrast, the seed already contains a working `song_added_to_playlist` notification, which is exactly the asymmetry the issue reports.

**How I found the root cause.** The hint said the cause was architectural, not a typo, so I compared the two interaction handlers in `services/notification_service.py` line by line. `add_to_playlist` ends with a clear block: if `song.shared_by != added_by_user_id`, call `create_notification(...)`. I then read `rate_song` in full. It validates the score, upserts the `Rating`, commits, and returns. There is no `create_notification` call anywhere in it. That absence, right next to a function that does it correctly, was the confirmation.

**The root cause.** `rate_song` never notified anyone. The notification step that exists in the sibling action `add_to_playlist` was simply never implemented in the rating path. It was a missing step, not a wrong comparison, which is why no amount of tweaking existing lines would have surfaced it.

**My fix and side-effect check.** After the rating is committed, I added the same guarded notification block used by `add_to_playlist`: if `song.shared_by != user_id`, call `create_notification` with type `song_rated` and a body naming the rater, the song, and the score. I guarded on the sharer so you never get notified for rating your own song. I confirmed the score-validation and upsert behavior is unchanged (an out-of-range score still raises before any notification, and re-rating still updates the single `Rating` row). I added `tests/test_notifications.py` with three regression tests: a friend rating your song notifies you, rating your own song does not, and re-rating still notifies with the updated score. All three pass.

While writing these tests I found a separate, pre-existing defect unrelated to the five issues: `add_to_playlist` adds songs via `playlist.songs.append(...)`, which cannot populate the NOT NULL `position` and `added_by` columns on the `playlist_entries` join table, so a live add raises `IntegrityError`. It is out of scope for this bug hunt so I left it untouched, but I am noting it here since I discovered it.

### Issue #2 — Friends Listening Now shows people from yesterday

**How I reproduced it.** Against the seeded database, `get_friends_listening_now(nova)` at first looked fine because all three of nova's friends had listens in the last 20 minutes, and the per-friend de-duplication hides each friend's older events behind their most recent one. To expose the window itself I created a friend whose single listen was 20 hours ago and nothing since. That friend appeared in the "listening now" feed, which is wrong, 20 hours ago is yesterday, not now.

**How I found the root cause.** I opened `services/feed_service.py` and read `get_friends_listening_now` top to bottom. The query, ordering, and per-friend de-duplication were all correct. The only suspicious value was the module constant `RECENT_THRESHOLD = timedelta(hours=24)`, used to compute `cutoff = now - RECENT_THRESHOLD`. A feed literally called "listening now" filtering on a full 24-hour window is the mismatch. The seed file confirmed the intent: it labels one group of events "within the past 30 minutes, should appear in listening now" and another "older events, should NOT appear in listening now after fix."

**The root cause.** The recency window was `timedelta(hours=24)`, so any friend who listened at any point in the previous day passed the `listened_at >= cutoff` filter and was reported as currently listening. The filter logic was correct; the threshold magnitude was wrong for a "now" feed. The reason it did not always show for the seeded primary user is that per-friend de-duplication masks a friend's stale events whenever that same friend also has a fresh one, so the bug only surfaces for a friend whose most recent listen is itself stale.

**My fix and side-effect check.** I changed `RECENT_THRESHOLD` to `timedelta(minutes=30)`, matching the seed's stated definition of recent. I verified both sides of the boundary with a new test file `tests/test_feed.py`: a friend who listened 10 minutes ago still appears, and a friend who listened 20 hours ago is excluded. I also confirmed `get_activity_feed` is unaffected, it does not use `RECENT_THRESHOLD` at all (it returns the most recent N events regardless of age), so narrowing the constant only touches the listening-now feed as intended.

### Issue #3 — The same song keeps showing up twice in search

**How I reproduced it.** This one was subtle. Calling `search_songs("Crown Heights")` (a song with three tags) returned the song exactly once, and the provided test `test_search_no_duplicates_multi_tag_song` passed. So the duplicate did not surface at the service output. I did not stop there. I ran the same underlying query shape with `select()` and `session.execute()` instead of the legacy `Query`, and it returned three identical rows for that one three-tag song. So the fan-out is real; it was just being hidden.

**How I found the root cause.** I read `services/search_service.py`. The query does `db.session.query(Song).outerjoin(song_tags, Song.id == song_tags.c.song_id)`. The join to `song_tags` is never used, not in the filter, not in the output, tags are loaded separately through the `Song.tags` relationship inside `to_dict()`. A one-to-many outer join with no de-duplication produces one row per matching tag, so a song with three tags yields three rows. The reason it looked fine is that SQLAlchemy 2.0's legacy `Query`, when selecting whole entities, de-duplicates results by primary key before returning them. That ORM uniquing masks the fan-out at the `.all()` boundary. The bug is conditional exactly as the hint said, it only fans out for songs with more than one tag, and it is masked whenever results are consumed through entity uniquing.

**The root cause.** The `outerjoin(song_tags, ...)` multiplies rows by tag count and serves no purpose in this query. It is a latent duplication bug. Under the current legacy-`Query` code path the duplicate rows are collapsed by ORM identity uniquing, but the moment results are consumed without that uniquing (a `select()` executed via `session.execute`, a `.count()`, or streaming rows) the same song appears once per tag. That is the "shows up twice" (or three times) behavior.

**My fix and side-effect check.** I removed the unused `outerjoin(song_tags, ...)` entirely, leaving a plain filter on title or artist, and dropped the now-unused `Tag` and `song_tags` imports. I verified three things afterward. First, the raw row-level query now returns exactly one row for the three-tag song (down from three). Second, the tags are still present in the output, because they come from the `Song.tags` relationship in `to_dict()`, not from the join, so removing the join changed nothing about what is returned. Third, all five search tests still pass, including the no-tag and single-tag cases and the empty-result case. The fix removes the fan-out at its source rather than papering over it with `.distinct()`.

<!-- RCA-ANCHOR -->
