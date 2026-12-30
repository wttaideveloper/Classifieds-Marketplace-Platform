# Meetings and calendar: assessment and open items (29 December 2026)

## 1. Teams meetings through the calendar (assessed, not implemented)

**Why consider it.** IHP creates Teams meetings directly (`/me/onlineMeetings`), with no calendar event. Microsoft's transcript list API is
documented as not supporting meetings created that way, so **today's Teams meetings cannot supply transcripts**.

**The change.** Create a calendar event with an online Teams meeting (`POST /me/events`, `isOnlineMeeting: true`, `onlineMeetingProvider: "teamsForBusiness"`).

| Area | Impact |
|---|---|
| Permissions | The meeting connection needs `Calendars.ReadWrite` in addition. Every Teams business must reconnect |
| Account | Needs an Exchange Online mailbox |
| Calendar | The meeting appears in the organiser's Outlook calendar. Add no attendees, or Microsoft sends its own invitations |
| Calendar sync | **Would show two entries** when sync writes to the same Outlook calendar. Sync must take over the meeting's event, as it already does for Google Meet (today it does that for Google only) |
| Stored ids | The meeting's id becomes an event id. Old and new meetings must be told apart, so update and delete use the right API |
| Transcripts | The online meeting id is looked up from the join link before transcripts can be read |
| Retry safety | A calendar event takes a `transactionId` against repeated creates; to be confirmed before relying on it |

**Recommendation.** Add it as an opt-in for businesses that want transcripts, keep existing meetings and the current method for everyone else.
**Before building:** prove with one real Microsoft 365 test account that a meeting created this way returns a transcript through the API, and which
admin consent that needs.

## 2. Transcripts (tables built, nothing fills them)

The two tables exist (revision `a8b2f6d0e5a7`), independent of the meeting provider. There is no fetch job and no API, so nothing is stored or readable yet.

| Record | Fields |
|---|---|
| `meeting_transcript` | business, resource (event / session / training / booking), provider, provider meeting id, language, started/ended, status (`pending`, `available`, `unavailable`, `failed`), consent reference, fetched at, delete after |
| `meeting_transcript_segment` | transcript, order, speaker label, matched IHP user (optional), start and end offset (ms), text |

Speaker labels and text must be written through `meeting_crypto.encrypt`; whoever builds the fetch job has to do that, and delete rows past `delete_after`. AI recommendations would read only transcripts whose consent allows it.

**To decide:** who may read one; who must consent, and what happens if one person refuses; how long it is kept; whether participants can ask for deletion;
whether AI use needs its own consent. Google Meet deletes transcript entries 30 days after a meeting, so fetching cannot wait, and needs a Workspace edition with transcription.

## 3. CalDAV: resync duplicates and rescheduling (defensive fix made, not reproduced)

Reported in testing. The reports themselves have not reached the backend yet.

**Possible single cause (unverified).** An existing entry is updated with `If-Match: *`. If the calendar server answers 412 although the entry exists:
- **resync** treats it as deleted and writes a new entry, leaving the old one: a duplicate on every resync;
- **rescheduling** marks the item `missing_externally` and the old time stays in the calendar.

The fake server in the tests follows the standard, so tests would not show this.

**Needed from the tester:** server (iCloud, Zoho, other); the sync item's `status` and `last_error` after rescheduling; whether duplicates appear after every resync
or once; whether the chosen calendar was changed in between (entries in the old calendar are left there by design).

**Fix made:** on 412 the entry is now looked up and overwritten if it exists; only a missing entry is created anew. It is not confirmed that this is what the tester saw, and copies already made stay in the calendar.

**Update 30 December:** the reports arrived; further fixes and the answers are in [calendar-meetings-forms-answers.md](calendar-meetings-forms-answers.md).
