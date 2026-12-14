# Gamification: points, badges, levels and the leaderboard

For the web and mobile developers. Base path `/api/v1/gamification`. Run `alembic upgrade head` first (migration `i8f2d5b0e4a7`: five new tables, nothing existing changes).

**Ownership is still to be finalised**, so this is deliberately neutral: it is configurable by a Super Admin, other systems can report events into it (`POST /admin/events`), and `GAMIFICATION_ENABLED=false` switches awarding off without losing anything already earned.

## How it works
Something worth rewarding happens → the platform calls `gamification_service.record(...)` → the person gets the points the rule for that event is worth → any badge they now qualify for is awarded and they get an in-app notification (category `gamification`).
- **Once per source.** The same event reported twice counts once (a booking can only pay out once, however often its status is set).
- **Never breaks the caller.** A failure is logged and ignored.
- **Daily limit** per rule stops farming.
- Changing a rule or badge applies from then on; points already awarded are never taken back.

### Events wired in today (built-in defaults)
| `event_key` | When | Points | Daily limit |
|---|---|---|---|
| `appointment_completed` | a service booking is marked completed (the customer is rewarded) | 20 | none |
| `review_approved` | a product or service review is published (new reviews are published at once) or a moderator approves one | 10 | 5 |
| `feedback_sent` | a feedback, suggestion or defect report is sent | 5 | 3 |
| `feedback_response` | a feedback form (one tap or questionnaire) is answered (`docs/feedback-loop.md`) | 2 | 5 |
| `program_checkin`, `event_attended`, `course_completed` | defined and ready, but **not triggered by the platform yet**: report them with `POST /admin/events` or wire the module in | 5 / 15 / 30 | 5 / none / none |

### Badges (defaults)
`first_appointment` (1 completed appointment), `regular` (5), `reviewer` (3 published reviews), `helper` (3 reports), `bronze` / `silver` / `gold` (100 / 500 / 1000 points). A badge is `metric: count` (awards of one `event_key`) or `metric: points` (total points).

### Levels
A level is 100 points (`GAMIFICATION_LEVEL_POINTS`): level = points // 100 + 1.

## Endpoints
| | |
|---|---|
| `GET /me` | total points, level, `points_to_next_level`, `rank`, earned `badges`, `next_badges` |
| `PUT /me/settings` `{"show_on_leaderboard": false}` | hide me from the leaderboard. I still earn; I have no rank |
| `GET /me/points` | my points history, newest first |
| `GET /leaderboard?period=all\|month\|week&limit=` | ranked list; ties share a rank; `is_me` marks the caller. Shows a display name (never an email address; "Member" when unknown) |
| `GET /badges` | the badges that can be earned |
| `GET /admin/rules`, `PUT /admin/rules/{event_key}` | Super Admin: what an event is worth (`label`, `points`, `daily_limit`, `active`). A new key creates a new kind of event |
| `GET /admin/badges`, `PUT /admin/badges/{code}` | Super Admin: create or change a badge, or switch one off (`active: false`) |
| `POST /admin/events` | Super Admin: report an event for a person (`user_id`, `event_key`, `source_id`, `display_name`). The rule must exist (422 `UNKNOWN_EVENT`) |

## Not covered
- Rewards that cost points (redeeming), teams, streaks, and per-tenant leaderboards.
- Points are awarded to customers for their own actions; providers are not rewarded for completing appointments.
