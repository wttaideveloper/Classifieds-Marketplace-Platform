# Push notification payloads and deep linking

Read from the backend code on branch `shree`. Staging was not checked and no real push was sent.
128 push types: 97 examples were recorded while the automated tests ran the real senders (test data), 31 were written from the code. Machine-readable copy: `push-notification-examples.json`.

## Warnings: read before building the router

1. **Event registration pushes have no `category`** (confirmation, cancellation, reminder, schedule change, announcement, waitlist offer, event payment and refund). `data` holds only ids, so a reminder, a cancellation and an announcement look the same. Fallback for now: if `category` and `type` are missing and `event_id` is present, open the event.
2. **Feedback prompts have no `category`, and `data.action` is not valid JSON.** It arrives as `{'type': 'feedback_prompt', ...}` with single quotes. `changes` on schedule change is the same.
3. **Every value is a string**, including numbers and booleans: `"True"`, `"False"`, `"3"`.
4. **There is no `notification_id` in a push**, so a tap cannot mark the inbox item as read by id.
5. **Training uses two spellings:** `enrolment_id` and `enrollment_id`. Read both.
6. Ignore keys you do not know. Fields with no value are left out. `reason` and `comment` are never pushed; fetch them from the screen.
7. An event registration push carries the entry code (`qr_code`, also in the text), and an event reminder's text contains the meeting link. Both can show on a lock screen.

## What arrives on the device (FCM)

```json
{
  "notification": {
    "title": "Booking confirmed",
    "body": "Your booking for Physiotherapy is confirmed for Fri 15 Jan, 10:30."
  },
  "data": {
    "category": "service_booking_confirmed",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111"
  },
  "android": {
    "priority": "high",
    "collapse_key": "(chat and group messages only)",
    "notification": {
      "tag": "(chat and group messages only)"
    }
  },
  "apns": {
    "payload": {
      "aps": {
        "thread-id": "(chat and group messages only)"
      }
    }
  }
}
```

- There is no `click_action` or route field. Route from `data`, both when the app is in the background and when it was closed.
- `placement` (`top` or `bottom`) says how to show it in the foreground.
- Register the device: `POST /api/v1/devices/register` `{"token": "...", "platform": "ios|android|web"}`. Nothing is pushed to a user with no token or with push switched off.

## Suggested routing order

1. `data.deep_link`, when present (blog posts, event discussion, groups, provider onboarding). These are web-style paths; map them to app screens.
2. Else `data.category` (or `data.type`), using the tables below.
3. Else `data.action` (feedback prompt).
4. Else `data.event_id` (event pushes).
5. Else open the notifications screen.

## How to test

To replay any example on a real device, a business admin or provider account (not Super Admin) can send its `data` as `metadata`, to themselves or to someone in their own business:

```json
POST /api/v1/notifications/send-to-users
{
  "title": "Test",
  "message": "Deep link test",
  "user_ids": [
    "<your user id>"
  ],
  "channels": [
    "push"
  ],
  "metadata": {
    "category": "order_shipped",
    "entity_type": "order",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "order_id": "11111111-1111-4111-8111-111111111111",
    "status": "shipped"
  }
}
```

Keep `category` inside `metadata`: the top-level `category` is not pushed. Send values as strings. `GET /api/v1/notifications/push-diagnostics` shows whether your device is registered. `POST /api/v1/notifications/test-push` sends a chat-type test only.

## Index

### Chat and groups

Open: Open the conversation with `conversation_id`. Groups: `deep_link` when present.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `chat_message` | Other person in a 1:1 chat | attachment_type, category, conversationId, conversation_id, messageId, message_id, preview, sender_name, type |
| `group_message` | Group members | attachment_type, category, conversationId, conversation_id, messageId, message_id, preview, sender_name, type |
| `group_invitation` | Invited person | category, context_id, context_type, conversation_id, group_kind, placement |
| `group_invitation_accepted` | Inviter | action, category, conversation_id, deep_link, entity_id, entity_type, group_name, member_name, member_user_id, placement, responded_at |
| `group_invitation_declined` | Inviter | action, category, conversation_id, deep_link, entity_id, entity_type, group_name, member_name, member_user_id, placement, responded_at |
| `group_removed` | Removed member (the group can no longer be opened) | category, conversation_id |
| `group_role_changed` | The member | category, conversation_id, role |
| `group_reaction` | Message author | actor_name, actor_user_id, category, conversation_id, deep_link, emoji, entity_id, entity_type, group_name, message_id, message_preview |
| `group_report_status` | Reporter | category, conversation_id, deep_link, entity_id, entity_type, group_name, report_id, status |

### Shop orders

Open: Order details, `order_id`. Staff categories open the business's order screen.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `order_processing` | Customer | category, entity_id, entity_type, order_id, status |
| `order_shipped` | Customer | carrier, category, entity_id, entity_type, order_id, status, tracking_number, tracking_url |
| `order_delivered` | Customer | category, entity_id, entity_type, order_id, status |
| `order_cancelled` | Customer; also the business when the customer cancelled | category, entity_id, entity_type, order_id, status |
| `order_cancellation_requested` | Business admins | category, entity_id, entity_type, order_id, status |
| `order_cancellation_rejected` | Customer | category, entity_id, entity_type, order_id, status |

### Service bookings

Open: Booking details, `booking_id`. The same category can go to the customer, the provider and the business: choose the screen by the signed-in role.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `service_booking_new` | Provider and business admins | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_confirmed` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_pending_approval` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_payment_due` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, hold_expires_at, placement, service_id, service_name, starts_at, status |
| `service_booking_expired` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_cancelled` | Customer, provider, business | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_cancellation_requested` | Business admins, provider | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_cancellation_rejected` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_completed` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_no_show` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reminder` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, kind, placement, service_id, service_name, starts_at, status |
| `service_booking_provider_reminder` | Provider | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, kind, placement, service_id, service_name, starts_at, status |
| `service_booking_meeting_available` | Customer, provider | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, placement, service_id, service_name, starts_at, status |
| `service_booking_meeting_updated` | Customer, provider | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reschedule_requested` | Business admins | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reschedule_proposed` | Customer | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_rescheduled` | Customer, business, provider | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reschedule_declined` | The other side | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reschedule_withdrawn` | The other side | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |
| `service_booking_reschedule_expired` | Both sides | booking_id, booking_reference, category, delivery_mode, entity_id, entity_type, service_id, service_name, starts_at, status |

### Payments, invoices and refunds

Open: Payment, invoice or refund details by `entity_type` + `entity_id`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `payment_succeeded` | Payer | amount, category, currency, entity_id, entity_type, invoice_id, payment_id, purchase_id, purchase_type, status |
| `payment_received` | Business admins | amount, category, currency, entity_id, entity_type, invoice_id, payment_id, purchase_id, purchase_type, status |
| `payment_failed` | Payer | amount, can_retry, category, currency, entity_id, entity_type, failure_message, payment_id, placement, purchase_id, purchase_type, status |
| `payment_retry_reminder` | Payer | amount, can_retry, category, currency, entity_id, entity_type, payment_id, placement, purchase_id, purchase_type, status |
| `payment_under_review` | Payer | amount, audience, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, status |
| `payment_review_required` | Super Admins and business admins (see `audience`) | amount, audience, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, risk_score, status |
| `invoice_generated` | Customer | amount, category, currency, doc_type, download_path, entity_id, entity_type, invoice_id, invoice_number, payment_id |
| `refund_requested` | Business admins | amount, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, refund_id, status |
| `refund_approved` | Payer | amount, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, refund_id, status |
| `refund_rejected` | Payer | amount, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, refund_id, status |
| `refund_completed` | Payer | amount, category, currency, destination, entity_id, entity_type, payment_id, purchase_id, purchase_type, refund_id, status |
| `refund_escalated` | Super Admins | amount, category, currency, entity_id, entity_type, payment_id, purchase_id, purchase_type, refund_id, sla_due_at, status |
| `settlement_completed` | Business admins | category, currency, entity_id, entity_type, net_amount, payout_reference, period_end, period_start, reference, settlement_id |

### Finance and platform alerts (admins)

Open: Admin settings screens.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `tax_rule_updated` | Super Admins | action, actor_name, category, country, entity_id, entity_type, name, rate, rule_id, rule_key, state, tax_type, version |
| `tax_provider_failure` | Super Admins | category, country, entity_id, entity_type, error_code, event, mode, purchase_id, purchase_type, state, tenant_id |
| `tax_fallback_used` | Super Admins | category, country, entity_id, entity_type, error_code, event, mode, purchase_id, purchase_type, state, tenant_id |
| `tax_registration_expiring` | Super Admins | category, country, days_left, entity_id, entity_type, type, valid_until |
| `payment_gateway_connection_failed` | Super Admins | category, checked_at, entity_id, entity_type, previous_status, provider, status |
| `payment_gateway_disconnected` | Super Admins | category, checked_at, entity_id, entity_type, previous_status, provider, status |
| `payment_gateway_restored` | Super Admins | category, checked_at, entity_id, entity_type, previous_status, provider, status |
| `calendar_reconnect_needed` | Business admins | category, entity_type, provider, tenant_id |
| `calendar_event_missing` | Business admins | category, entity_type, item_id, resource_id, resource_type, tenant_id |
| `calendar_sync_failed` | Business admins | category, entity_type, error, item_id, resource_id, resource_type, tenant_id |

### Event registrations and reminders (no `category` in the push, see the warnings)

Open: Event details or the person's registration, `event_id`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `booking_confirmed` | Attendee | event_id, qr_code, registration_id |
| `event_cancelled` | Attendee | cancelled_by, event_id, registration_id |
| `event_reminder` | Attendee | event_id, placement, registration_id |
| `event_schedule_change` | Attendee | changes, event_id, registration_id |
| `event_announcement` | Attendee (only when the announcement asks for push) | event_id, registration_id |
| `event_waitlist_offer` | Waitlisted person | event_id, waitlist_id |
| `payment_success` | Attendee | amount, event_id, order_id |
| `payment_failed (event)` | Attendee | event_id, order_id, placement |
| `refund_status` | Attendee | event_id, id, status |

### Event discussion and feedback

Open: Use `deep_link`. Feedback: the event's feedback screen for admins.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `event_discussion_announcement` | Participants | author_name, category, deep_link, entity_id, entity_type, event_id, event_name, message_id, occurred_at, status |
| `event_discussion_reply` | Person replied to | author_name, category, deep_link, entity_id, entity_type, event_id, event_name, message_id, occurred_at, parent_id, status |
| `event_discussion_reply_nudge` | Person replied to | category, deep_link, entity_id, entity_type, event_id, event_name, message_id, nudge, occurred_at, parent_id, status |
| `event_discussion_flagged` | Event admins | author_name, category, deep_link, entity_id, entity_type, event_id, event_name, is_appeal, message_id, occurred_at, status |
| `event_discussion_pending_review` | Event admins | category, deep_link, entity_id, entity_type, event_id, event_name, nudge, occurred_at, pending_count, status |
| `event_discussion_approved` | Author | category, deep_link, entity_id, entity_type, event_id, event_name, message_id, occurred_at, status |
| `event_discussion_deleted` | Author | category, deep_link, entity_id, entity_type, event_id, event_name, message_id, occurred_at, status |
| `event_feedback_submitted` | Business admins and Super Admins | attendee_name, category, entity_id, entity_type, event_id, event_title, feedback_id, form_id, item_id, item_name, rating, submitted_at |

### Training

Open: The training, `training_id`. Admin categories open the training's approval or enrolment screen.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `training_new` | Users of the business | category, training_id |
| `training_enrolment_confirmation` | Learner | category, enrolment_id, status, training_id |
| `training_enrollment_accepted` | Learner | category, enrollment_id, entity_id, entity_type, status, training_id |
| `training_enrollment_rejected` | Learner | category, enrollment_id, entity_id, entity_type, status, training_id |
| `enrolment_cancelled` | Learner | category, enrolment_id, status, training_id |
| `training_announcement` | Enrolled learners | announcement_id, category, training_id |
| `training_answer` | Learner who asked | category, discussion_id, training_id |
| `training_reminder` | Learner | category, date, kind, placement, training_id |
| `training_final_day` | Learner | category, date, kind, training_id |
| `training_deadline_reminder` | Learner | category, date, days_left, deadline_source, kind, percent_complete, placement, training_id |
| `training_certificate` | Learner | category, certificate_url, training_id |
| `training_enrollment_requested` | Business admins | category, enrollment_id, entity_id, entity_type, learner_id, learner_name, source, status, training_id, training_name |
| `training_enrolled` | Business admins | category, enrollment_id, entity_id, entity_type, status, training_id |
| `training_question_posted` | Business admins | category, discussion_id, entity_id, entity_type, learner_id, learner_name, training_id, training_name |
| `training_submitted` | Super Admins | category, entity_id, entity_type, status, training_id |
| `training_approved` | Business admins | category, entity_id, entity_type, status, training_id |
| `training_rejected` | Business admins | category, entity_id, entity_type, status, training_id |
| `training_changes_requested` | Business admins | category, entity_id, entity_type, status, training_id |

### eBooks

Open: The eBook, `ebook_id`, inside `training_id` / `lesson_id`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `ebook_submitted` | Super Admins | category, ebook_id, entity_id, entity_type, lesson_id, lesson_title, section_id, status, training_id, training_title, version |
| `ebook_approved` | Person who sent it | category, ebook_id, entity_id, entity_type, lesson_id, lesson_title, published, section_id, status, training_id, training_title, version |
| `ebook_changes_requested` | Person who sent it | category, ebook_id, entity_id, entity_type, lesson_id, lesson_title, section_id, status, training_id, training_title, version |

### Blog and news

Open: Posts: `deep_link`. Comments: the post by `post_slug`, then `comment_id`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `blog_post_submitted` | Super Admins | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, is_edit, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_approved` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_published` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_changes_requested` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_rejected` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_unpublished` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_post_deleted` | Author | author_id, author_name, business_name, category, deep_link, enterprise_id, entity_id, entity_type, kind, occurred_at, post_id, post_type, slug, status, tenant_id, title |
| `blog_comment_removed` | Comment author | category, comment_id, entity_id, entity_type, post_id, post_slug, status |
| `blog_comment_restored` | Comment author | category, comment_id, entity_id, entity_type, post_id, post_slug, status |
| `blog_comment_review_requested` | Super Admins | category, comment_id, entity_id, entity_type, post_id, post_slug, status |

### Reviews (training, product, service, event)

Open: The item by `entity_type` + `entity_id`, then `review_id`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `review_submitted` | Business admins and Super Admins | category, entity_id, entity_type, item_id, item_name, learner_name, rating, resubmitted, review_id, status, training_id |
| `review_approved` | Review author | category, entity_id, entity_type, product_id, review_id, status |
| `review_pending` | Review author | category, entity_id, entity_type, review_id, status, training_id |
| `review_rejected` | Review author | category, entity_id, entity_type, product_id, review_id, status |
| `review_deleted` | Review author (training and event reviews) | action, category, entity_id, entity_type, item_id, item_name, new_status, recipient, review_id, status, training_id |

### Meetings (Zoom, Meet, Teams)

Open: The event or training by `event_id` / `training_id`. Others open meeting settings.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `meeting_link_added` | Registered / enrolled people | category, event_id |
| `meeting_link_changed` | Registered / enrolled people | category, training_id |
| `meeting_link_failed` | Organisers | category, provider, resource_id, resource_type |
| `meeting_reconnect_needed` | Person who connected the account | category, provider |
| `meeting_provider_disabled` | People using that provider | category, provider |

### Provider onboarding

Open: Use `deep_link`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `provider_application_submitted` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_changes_requested` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_approved` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_rejected` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_suspended` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_reinstated` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_application_queued` | Super Admins | application_id, category, deep_link, entity_id, entity_type |
| `provider_portal_access_ready` | Applicant | application_id, category, deep_link, entity_id, entity_type |
| `provider_portal_access_failed` | Super Admins | application_id, category, deep_link, entity_id, entity_type |
| `provider_credential_expiring` | Provider | application_id, category, deep_link, entity_id, entity_type |
| `provider_credential_expiring_admin` | Super Admins | application_id, category, deep_link, entity_id, entity_type |

### Feedback prompts (no `category` in the push)

Open: The feedback form named in `action`.

| `category` | Sent to | Keys in `data` |
|---|---|---|
| `feedback` | The person invited | action, placement |

## Not sent as push

These appear only in the notification list and on the live socket, so there is nothing to tap on the lock screen: `event_submitted`, `event_approved`, `event_rejected`, `event_changes_requested`, `event_contact`, `group_closed`, `group_reopened`, `group_report_filed`, `review_moderated`, `review_deleted` (the admin copy), `feedback` (defect reports) and `gamification`. Care groups also keep invitation answers, reactions and report updates in the app.

Notifications an admin writes by hand carry whatever `metadata` they typed. A **scheduled** one also carries `recipient_user_ids` and `channels` in `data`; ignore them.

## Examples

### Chat and groups

#### `chat_message` (recorded)

```json
{
  "notification": {
    "title": "Dr Rao",
    "body": "Your order has shipped"
  },
  "data": {
    "type": "chat_message",
    "category": "chat_message",
    "conversationId": "c90c3850-8d70-4990-beea-524c66612d5d",
    "conversation_id": "c90c3850-8d70-4990-beea-524c66612d5d",
    "messageId": "f2ba4ffe-37e9-4f3a-9fd2-97835a874613",
    "message_id": "f2ba4ffe-37e9-4f3a-9fd2-97835a874613",
    "preview": "Your order has shipped",
    "attachment_type": "none",
    "sender_name": "Dr Rao"
  }
}
```

#### `group_message` (recorded)

```json
{
  "notification": {
    "title": "event gccc",
    "body": "Hey, are we still meeting at 5?"
  },
  "data": {
    "type": "group_message",
    "category": "group_message",
    "conversationId": "2d803cf8-9d44-4a0a-afd5-f770ad4578aa",
    "conversation_id": "2d803cf8-9d44-4a0a-afd5-f770ad4578aa",
    "messageId": "9b3491f5-1054-4a45-8d0b-470e9c8520a9",
    "message_id": "9b3491f5-1054-4a45-8d0b-470e9c8520a9",
    "preview": "Hey, are we still meeting at 5?",
    "attachment_type": "none",
    "sender_name": "Dr Rao"
  }
}
```

#### `group_invitation` (recorded)

```json
{
  "notification": {
    "title": "You have been invited to an event group",
    "body": "You are invited to the group for the event \"Wellness Day\". Open the invitation to see who is in it. You see nothing until you accept."
  },
  "data": {
    "conversation_id": "0a018517-1363-4beb-a308-ea57478e1970",
    "group_kind": "program",
    "context_type": "event",
    "context_id": "59589556-71b7-4885-8722-aeb3781ffcb0",
    "category": "group_invitation",
    "placement": "top"
  }
}
```

#### `group_invitation_accepted` (recorded)

```json
{
  "notification": {
    "title": "Invitation accepted",
    "body": "Dr Mehta accepted your invitation to Yoga batch Oct 2026."
  },
  "data": {
    "conversation_id": "5ba095aa-ad6c-4b27-b519-5e7500bac18c",
    "group_name": "Yoga batch Oct 2026",
    "member_user_id": "ee79fdbc-a582-4ee5-b4bf-748a60cff890",
    "member_name": "Dr Mehta",
    "action": "accepted",
    "responded_at": "2026-12-27T07:20:39Z",
    "entity_type": "group",
    "entity_id": "5ba095aa-ad6c-4b27-b519-5e7500bac18c",
    "deep_link": "/groups/5ba095aa-ad6c-4b27-b519-5e7500bac18c",
    "category": "group_invitation_accepted",
    "placement": "top"
  }
}
```

#### `group_invitation_declined` (recorded)

```json
{
  "notification": {
    "title": "Invitation declined",
    "body": "Priya Sharma declined your invitation to Yoga batch Oct 2026."
  },
  "data": {
    "conversation_id": "3df8cda1-e604-4497-adae-4d38e2e86350",
    "group_name": "Yoga batch Oct 2026",
    "member_user_id": "ef8ade4a-49ef-4a6e-b8c5-a00d46ada014",
    "member_name": "Priya Sharma",
    "action": "declined",
    "responded_at": "2026-12-27T07:22:08Z",
    "entity_type": "group",
    "entity_id": "3df8cda1-e604-4497-adae-4d38e2e86350",
    "deep_link": "/groups/3df8cda1-e604-4497-adae-4d38e2e86350",
    "category": "group_invitation_declined",
    "placement": "top"
  }
}
```

#### `group_removed` (recorded)

```json
{
  "notification": {
    "title": "You were removed from a group",
    "body": "You no longer have access to this group."
  },
  "data": {
    "conversation_id": "7d737342-e7c5-4c1c-b2b3-80d745f137d8",
    "category": "group_removed"
  }
}
```

#### `group_role_changed` (recorded)

```json
{
  "notification": {
    "title": "Your role in a group changed",
    "body": "You are now an admin of the group."
  },
  "data": {
    "conversation_id": "3cacab2c-10de-4db9-a48f-3486b9eefb17",
    "role": "admin",
    "category": "group_role_changed"
  }
}
```

#### `group_reaction` (recorded)

```json
{
  "notification": {
    "title": "Yoga batch Oct 2026",
    "body": "Priya Sharma reacted 👍 to your message: see you tomorrow"
  },
  "data": {
    "conversation_id": "b56e2151-0932-4548-b17b-09b8de0e44af",
    "group_name": "Yoga batch Oct 2026",
    "message_id": "94dc866a-c63f-4277-9415-44270873bd97",
    "actor_user_id": "688f1c48-9459-440a-93e8-687206065039",
    "actor_name": "Priya Sharma",
    "emoji": "👍",
    "message_preview": "see you tomorrow",
    "entity_type": "group_message",
    "entity_id": "94dc866a-c63f-4277-9415-44270873bd97",
    "deep_link": "/groups/b56e2151-0932-4548-b17b-09b8de0e44af?message=94dc866a-c63f-4277-9415-44270873bd97",
    "category": "group_reaction"
  }
}
```

#### `group_report_status` (recorded)

```json
{
  "notification": {
    "title": "Your report was updated",
    "body": "Your report about Yoga batch Oct 2026 is being reviewed."
  },
  "data": {
    "conversation_id": "d448b374-06e1-4d79-b16e-3d6c260bd8c9",
    "group_name": "Yoga batch Oct 2026",
    "report_id": "b5196460-bfca-4d96-8d48-09b7ba551b03",
    "status": "reviewing",
    "entity_type": "group_report",
    "entity_id": "b5196460-bfca-4d96-8d48-09b7ba551b03",
    "deep_link": "/groups/my-reports/b5196460-bfca-4d96-8d48-09b7ba551b03",
    "category": "group_report_status"
  }
}
```

### Shop orders

#### `order_processing` (from code)

```json
{
  "notification": {
    "title": "Order being prepared",
    "body": "(text)"
  },
  "data": {
    "category": "order_processing",
    "order_id": "11111111-1111-4111-8111-111111111111",
    "entity_type": "order",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "status": "processing"
  }
}
```

#### `order_shipped` (recorded)

```json
{
  "notification": {
    "title": "Order shipped",
    "body": "Your order #BA0386C6 is on its way with Blue Dart. Tracking number: BD123."
  },
  "data": {
    "category": "order_shipped",
    "order_id": "ba0386c6-f537-4706-a399-a0ad4ae90b5b",
    "entity_type": "order",
    "entity_id": "ba0386c6-f537-4706-a399-a0ad4ae90b5b",
    "status": "shipped",
    "carrier": "Blue Dart",
    "tracking_number": "BD123",
    "tracking_url": "https://t.example/BD123"
  }
}
```

#### `order_delivered` (from code)

```json
{
  "notification": {
    "title": "Order delivered",
    "body": "(text)"
  },
  "data": {
    "category": "order_delivered",
    "order_id": "11111111-1111-4111-8111-111111111111",
    "entity_type": "order",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "status": "delivered"
  }
}
```

#### `order_cancelled` (recorded)

```json
{
  "notification": {
    "title": "Order cancelled",
    "body": "A customer cancelled order #5FA2C4B5."
  },
  "data": {
    "category": "order_cancelled",
    "order_id": "5fa2c4b5-85a7-4038-93c8-068e951bf07f",
    "entity_type": "order",
    "entity_id": "5fa2c4b5-85a7-4038-93c8-068e951bf07f",
    "status": "cancelled"
  }
}
```

#### `order_cancellation_requested` (recorded)

```json
{
  "notification": {
    "title": "Cancellation requested",
    "body": "A customer asked to cancel order #EE6E0C1D."
  },
  "data": {
    "category": "order_cancellation_requested",
    "order_id": "ee6e0c1d-fa5a-40cd-b6f3-49a9d8fb2074",
    "entity_type": "order",
    "entity_id": "ee6e0c1d-fa5a-40cd-b6f3-49a9d8fb2074",
    "status": "cancellation_requested"
  }
}
```

#### `order_cancellation_rejected` (recorded)

```json
{
  "notification": {
    "title": "Cancellation not approved",
    "body": "The store did not approve your request to cancel order #7863AF3C."
  },
  "data": {
    "category": "order_cancellation_rejected",
    "order_id": "7863af3c-e926-4bac-af25-87fdfce6015d",
    "entity_type": "order",
    "entity_id": "7863af3c-e926-4bac-af25-87fdfce6015d",
    "status": "confirmed"
  }
}
```

### Service bookings

#### `service_booking_new` (recorded)

```json
{
  "notification": {
    "title": "New appointment",
    "body": "A new appointment has been booked and paid for Wellness Consultation on Wed 30 Dec, 12:52."
  },
  "data": {
    "category": "service_booking_new",
    "booking_id": "66f275bb-de71-4719-b33b-b8dc31513e71",
    "booking_reference": "SB-42B72A456D",
    "service_id": "cbeb98e1-414c-4509-89a5-0a999706fa19",
    "service_name": "Wellness Consultation",
    "entity_type": "service_booking",
    "entity_id": "66f275bb-de71-4719-b33b-b8dc31513e71",
    "starts_at": "2026-12-30T12:52:53.410693+05:30",
    "delivery_mode": "in_person",
    "status": "confirmed"
  }
}
```

#### `service_booking_confirmed` (recorded)

```json
{
  "notification": {
    "title": "Booking confirmed",
    "body": "Your booking for Kids Fitness Program is confirmed for Wed 30 Dec, 10:00."
  },
  "data": {
    "category": "service_booking_confirmed",
    "booking_id": "6a0551ce-eb8b-4d3d-bfbd-edf8e85c0d6e",
    "booking_reference": "SB-6A0551CEEB",
    "service_id": "ce47ddde-4693-4dbe-a5b5-fcc8e76dbf63",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "6a0551ce-eb8b-4d3d-bfbd-edf8e85c0d6e",
    "starts_at": "2026-12-30T10:00:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_pending_approval` (from code)

```json
{
  "notification": {
    "title": "Booking received",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_pending_approval",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "pending"
  }
}
```

#### `service_booking_payment_due` (recorded)

```json
{
  "notification": {
    "title": "Complete your payment",
    "body": "Complete payment before 13:07 to confirm your booking for Kids Fitness Program."
  },
  "data": {
    "category": "service_booking_payment_due",
    "booking_id": "df0889c2-16c9-414f-822d-9307572e32b1",
    "booking_reference": "SB-DF0889C216",
    "service_id": "7950993c-8546-4323-9638-831ee5a35260",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "df0889c2-16c9-414f-822d-9307572e32b1",
    "starts_at": "2026-12-30T10:00:00+05:30",
    "delivery_mode": "in_person",
    "status": "pending",
    "hold_expires_at": "2026-12-27T13:07:47.050982+05:30",
    "placement": "top"
  }
}
```

#### `service_booking_expired` (recorded)

```json
{
  "notification": {
    "title": "Booking expired",
    "body": "Your booking for Wellness Consultation has expired because payment was not completed. Please book again."
  },
  "data": {
    "category": "service_booking_expired",
    "booking_id": "6f4d5cbd-2c26-46a5-b417-e0019ce9b19a",
    "booking_reference": "SB-DE6692B734",
    "service_id": "3d0c3a36-e9cb-43ed-b53f-ec3e79b15ed2",
    "service_name": "Wellness Consultation",
    "entity_type": "service_booking",
    "entity_id": "6f4d5cbd-2c26-46a5-b417-e0019ce9b19a",
    "starts_at": "2026-12-30T12:52:54.299920+05:30",
    "delivery_mode": "in_person",
    "status": "expired"
  }
}
```

#### `service_booking_cancelled` (recorded)

```json
{
  "notification": {
    "title": "Booking cancelled",
    "body": "Your booking for Wellness Consultation on Wed 30 Dec, 12:52 was cancelled."
  },
  "data": {
    "category": "service_booking_cancelled",
    "booking_id": "2ca8bfb9-f019-4208-80bc-a111913814ca",
    "booking_reference": "SB-375A19469E",
    "service_id": "17c60799-ad4c-42fd-b2e2-4b8e9664d636",
    "service_name": "Wellness Consultation",
    "entity_type": "service_booking",
    "entity_id": "2ca8bfb9-f019-4208-80bc-a111913814ca",
    "starts_at": "2026-12-30T12:52:59.909160+05:30",
    "delivery_mode": "in_person",
    "status": "cancelled"
  }
}
```

#### `service_booking_cancellation_requested` (recorded)

```json
{
  "notification": {
    "title": "Cancellation requested",
    "body": "A customer asked to cancel the booking for Kids Fitness Program on Sun 27 Dec, 17:54."
  },
  "data": {
    "category": "service_booking_cancellation_requested",
    "booking_id": "0a2f23b0-872c-4baf-bf32-95b388316915",
    "booking_reference": "SB-0A2F23B087",
    "service_id": "ab731a3e-af95-486f-8941-a55a746f61e5",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "0a2f23b0-872c-4baf-bf32-95b388316915",
    "starts_at": "2026-12-27T17:54:17.887147+05:30",
    "delivery_mode": "in_person",
    "status": "cancellation_requested"
  }
}
```

#### `service_booking_cancellation_rejected` (recorded)

```json
{
  "notification": {
    "title": "Cancellation not approved",
    "body": "Your request to cancel the booking for Kids Fitness Program was not approved."
  },
  "data": {
    "category": "service_booking_cancellation_rejected",
    "booking_id": "1a1b64bd-0e0e-4a07-9995-91b3d695d674",
    "booking_reference": "SB-1A1B64BD0E",
    "service_id": "88d29195-77c2-4b7b-80c9-67ec821f2250",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "1a1b64bd-0e0e-4a07-9995-91b3d695d674",
    "starts_at": "2026-12-27T15:54:18.345320+05:30",
    "delivery_mode": "in_person",
    "status": "confirmed"
  }
}
```

#### `service_booking_completed` (recorded)

```json
{
  "notification": {
    "title": "Booking completed",
    "body": "Thank you for visiting Coaching."
  },
  "data": {
    "category": "service_booking_completed",
    "booking_id": "f5251a01-8eeb-4d26-b512-4615b995a33e",
    "booking_reference": "SB-F5251A018E",
    "service_id": "e41b1a48-dbd3-4358-8283-d3ad47c22881",
    "service_name": "Coaching",
    "entity_type": "service_booking",
    "entity_id": "f5251a01-8eeb-4d26-b512-4615b995a33e",
    "starts_at": "2026-12-27T12:41:17.280322+05:30",
    "delivery_mode": "in_person",
    "status": "completed"
  }
}
```

#### `service_booking_no_show` (recorded)

```json
{
  "notification": {
    "title": "Booking marked as missed",
    "body": "You did not attend your booking for Kids Fitness Program on Sun 27 Dec, 11:44."
  },
  "data": {
    "category": "service_booking_no_show",
    "booking_id": "0b4700fb-a92e-4d40-8bcb-49ec545bda0d",
    "booking_reference": "SB-0B4700FBA9",
    "service_id": "57d8b37b-25b4-43b7-9329-82d8c8fa2bce",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "0b4700fb-a92e-4d40-8bcb-49ec545bda0d",
    "starts_at": "2026-12-27T11:44:19.551623+05:30",
    "delivery_mode": "in_person",
    "status": "no_show"
  }
}
```

#### `service_booking_reminder` (recorded)

```json
{
  "notification": {
    "title": "Booking reminder",
    "body": "Kids Fitness Program starts at Sun 27 Dec, 13:22."
  },
  "data": {
    "category": "service_booking_reminder",
    "booking_id": "5edfc739-38e6-4476-b67b-ff867ff35865",
    "booking_reference": "SB-5EDFC73938",
    "service_id": "07c06a64-1e0c-4f84-a960-b7db3b9b6c23",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "5edfc739-38e6-4476-b67b-ff867ff35865",
    "starts_at": "2026-12-27T13:22:49.035266+05:30",
    "delivery_mode": "in_person",
    "status": "confirmed",
    "kind": "1h",
    "placement": "top"
  }
}
```

#### `service_booking_provider_reminder` (recorded)

```json
{
  "notification": {
    "title": "Upcoming appointment",
    "body": "Your next appointment, Kids Fitness Program, starts at Sun 27 Dec, 13:22."
  },
  "data": {
    "category": "service_booking_provider_reminder",
    "booking_id": "5edfc739-38e6-4476-b67b-ff867ff35865",
    "booking_reference": "SB-5EDFC73938",
    "service_id": "07c06a64-1e0c-4f84-a960-b7db3b9b6c23",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "5edfc739-38e6-4476-b67b-ff867ff35865",
    "starts_at": "2026-12-27T13:22:49.035266+05:30",
    "delivery_mode": "in_person",
    "status": "confirmed",
    "kind": "1h",
    "placement": "top"
  }
}
```

#### `service_booking_meeting_available` (recorded)

```json
{
  "notification": {
    "title": "Your session is ready to join",
    "body": "You can now join Kids Fitness Program. Open the booking to join."
  },
  "data": {
    "category": "service_booking_meeting_available",
    "booking_id": "16d2352b-8265-47df-8ac2-bba2f859b17f",
    "booking_reference": "SB-16D2352B82",
    "service_id": "4cc9c9ba-ce47-4da3-b579-0917063d8654",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "16d2352b-8265-47df-8ac2-bba2f859b17f",
    "starts_at": "2026-12-27T12:59:00.839548+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed",
    "placement": "top"
  }
}
```

#### `service_booking_meeting_updated` (recorded)

```json
{
  "notification": {
    "title": "Online session details updated",
    "body": "The joining details of Kids Fitness Program on Wed 30 Dec, 10:00 have changed. Open the booking to see them."
  },
  "data": {
    "category": "service_booking_meeting_updated",
    "booking_id": "9e7c4767-e1fd-4a14-afc8-2dd2f9b73d4f",
    "booking_reference": "SB-9E7C4767E1",
    "service_id": "ea8dedae-86f1-45f2-acc4-1951ec98ba41",
    "service_name": "Kids Fitness Program",
    "entity_type": "service_booking",
    "entity_id": "9e7c4767-e1fd-4a14-afc8-2dd2f9b73d4f",
    "starts_at": "2026-12-30T10:00:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_reschedule_requested` (from code)

```json
{
  "notification": {
    "title": "Reschedule requested",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_reschedule_requested",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_reschedule_proposed` (from code)

```json
{
  "notification": {
    "title": "New time proposed",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_reschedule_proposed",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_rescheduled` (from code)

```json
{
  "notification": {
    "title": "Appointment rescheduled",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_rescheduled",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_reschedule_declined` (from code)

```json
{
  "notification": {
    "title": "Reschedule declined",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_reschedule_declined",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_reschedule_withdrawn` (from code)

```json
{
  "notification": {
    "title": "Reschedule withdrawn",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_reschedule_withdrawn",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

#### `service_booking_reschedule_expired` (from code)

```json
{
  "notification": {
    "title": "Reschedule expired",
    "body": "(text)"
  },
  "data": {
    "category": "service_booking_reschedule_expired",
    "booking_id": "11111111-1111-4111-8111-111111111111",
    "booking_reference": "BK-000123",
    "service_id": "22222222-2222-4222-8222-222222222222",
    "service_name": "Physiotherapy",
    "entity_type": "service_booking",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "starts_at": "2027-01-15T10:30:00+05:30",
    "delivery_mode": "virtual",
    "status": "confirmed"
  }
}
```

### Payments, invoices and refunds

#### `payment_succeeded` (recorded)

```json
{
  "notification": {
    "title": "Payment successful",
    "body": "Your payment of INR 1,180.00 was successful."
  },
  "data": {
    "payment_id": "46a310e5-12af-4270-b7b9-1e5a9b326400",
    "entity_type": "payment",
    "entity_id": "46a310e5-12af-4270-b7b9-1e5a9b326400",
    "status": "succeeded",
    "purchase_type": "cart_order",
    "purchase_id": "ee6e0c1d-fa5a-40cd-b6f3-49a9d8fb2074",
    "amount": "1180.0000",
    "currency": "INR",
    "invoice_id": "9fd24fb9-765f-47e2-8776-12b5ce3a6a80",
    "category": "payment_succeeded"
  }
}
```

#### `payment_received` (recorded)

```json
{
  "notification": {
    "title": "Payment received",
    "body": "A customer paid INR 2,000.00."
  },
  "data": {
    "payment_id": "90812d33-3d15-42ca-b725-5bef2e1816f1",
    "entity_type": "payment",
    "entity_id": "90812d33-3d15-42ca-b725-5bef2e1816f1",
    "status": "succeeded",
    "purchase_type": "event_order",
    "purchase_id": "ac7043ed-5ed1-4ca1-9d34-d20974ead7f1",
    "amount": "2000.0000",
    "currency": "INR",
    "invoice_id": "f7c1dcf5-6a25-4e9f-88bd-25015ee317a9",
    "category": "payment_received"
  }
}
```

#### `payment_failed` (recorded)

```json
{
  "notification": {
    "title": "Payment failed",
    "body": "Your payment of INR 2,000.00 did not go through. You can try again."
  },
  "data": {
    "payment_id": "95ea6b96-62c5-4306-826d-00b79f5d17b0",
    "entity_type": "payment",
    "entity_id": "95ea6b96-62c5-4306-826d-00b79f5d17b0",
    "status": "failed",
    "purchase_type": "event_order",
    "purchase_id": "9ff25065-8bef-4447-855f-049e2fde1fb3",
    "amount": "2000.0000",
    "currency": "INR",
    "failure_message": "The card was declined",
    "can_retry": "True",
    "category": "payment_failed",
    "placement": "top"
  }
}
```

#### `payment_retry_reminder` (recorded)

```json
{
  "notification": {
    "title": "Finish your payment",
    "body": "Your payment of INR 1,000.00 did not go through. Try again to complete it."
  },
  "data": {
    "payment_id": "ddfceb86-0398-4caa-8a56-1288b4717036",
    "entity_type": "payment",
    "entity_id": "ddfceb86-0398-4caa-8a56-1288b4717036",
    "status": "failed",
    "purchase_type": "cart_order",
    "purchase_id": "c9df47da-e358-4799-9346-7d91cfe6a8e2",
    "amount": "1000.0000",
    "currency": "INR",
    "can_retry": "True",
    "category": "payment_retry_reminder",
    "placement": "top"
  }
}
```

#### `payment_under_review` (recorded)

```json
{
  "notification": {
    "title": "Payment being verified",
    "body": "Your payment of INR 500.00 is being verified. Please do not pay again."
  },
  "data": {
    "payment_id": "a07fe0c6-c833-4af3-822d-e98cdafa6f1b",
    "entity_type": "payment",
    "entity_id": "a07fe0c6-c833-4af3-822d-e98cdafa6f1b",
    "status": "review",
    "purchase_type": "service_order",
    "purchase_id": "73ca0950-6d1e-4888-8b6c-0fc3f8a19dd9",
    "amount": "500.0000",
    "currency": "INR",
    "audience": "customer",
    "category": "payment_under_review"
  }
}
```

#### `payment_review_required` (recorded)

```json
{
  "notification": {
    "title": "Payment needs a decision",
    "body": "A payment of INR 500.00 is held: new card, large amount."
  },
  "data": {
    "payment_id": "a07fe0c6-c833-4af3-822d-e98cdafa6f1b",
    "entity_type": "payment",
    "entity_id": "a07fe0c6-c833-4af3-822d-e98cdafa6f1b",
    "status": "review",
    "purchase_type": "service_order",
    "purchase_id": "73ca0950-6d1e-4888-8b6c-0fc3f8a19dd9",
    "amount": "500.0000",
    "currency": "INR",
    "risk_score": "80",
    "audience": "super_admin",
    "category": "payment_review_required"
  }
}
```

#### `invoice_generated` (recorded)

```json
{
  "notification": {
    "title": "Your invoice INV-2026-000001",
    "body": "Your invoice INV-2026-000001 for INR 1,180.00 is ready. You can download it from your invoices."
  },
  "data": {
    "invoice_id": "9fd24fb9-765f-47e2-8776-12b5ce3a6a80",
    "entity_type": "invoice",
    "entity_id": "9fd24fb9-765f-47e2-8776-12b5ce3a6a80",
    "invoice_number": "INV-2026-000001",
    "payment_id": "46a310e5-12af-4270-b7b9-1e5a9b326400",
    "doc_type": "invoice",
    "amount": "1180.0000",
    "currency": "INR",
    "download_path": "/api/v1/invoices/9fd24fb9-765f-47e2-8776-12b5ce3a6a80/download",
    "category": "invoice_generated"
  }
}
```

#### `refund_requested` (recorded)

```json
{
  "notification": {
    "title": "Refund requested",
    "body": "A customer asked for a refund of USD 5.00."
  },
  "data": {
    "refund_id": "0e565c7d-8cfb-41c8-bf58-3be5c6166318",
    "payment_id": "bbe8f8d5-e548-413f-81c5-718a19debbd1",
    "entity_type": "refund",
    "entity_id": "0e565c7d-8cfb-41c8-bf58-3be5c6166318",
    "status": "requested",
    "amount": "5.0000",
    "currency": "USD",
    "purchase_type": "cart_order",
    "purchase_id": "9ebafbac-b7c7-4eb5-b7d5-b715312ac89c",
    "category": "refund_requested"
  }
}
```

#### `refund_approved` (recorded)

```json
{
  "notification": {
    "title": "Refund approved",
    "body": "Your refund of INR 590.00 was approved and is being processed."
  },
  "data": {
    "refund_id": "98f4804c-4ed2-4856-8626-6988663cacb2",
    "payment_id": "36efba88-d4a3-485a-9ae0-1b20c001d52d",
    "entity_type": "refund",
    "entity_id": "98f4804c-4ed2-4856-8626-6988663cacb2",
    "status": "approved",
    "amount": "590.0000",
    "currency": "INR",
    "purchase_type": "cart_order",
    "purchase_id": "29ad7228-fcf3-474f-be0b-9bcb7406898a",
    "category": "refund_approved"
  }
}
```

#### `refund_rejected` (recorded)

```json
{
  "notification": {
    "title": "Refund not approved",
    "body": "Your refund request of INR 1,180.00 was not approved."
  },
  "data": {
    "refund_id": "db0c3cfe-8164-49ae-af35-10f6e7b6f622",
    "payment_id": "d7e0f358-fc42-4878-b1b8-485786b2fb13",
    "entity_type": "refund",
    "entity_id": "db0c3cfe-8164-49ae-af35-10f6e7b6f622",
    "status": "rejected",
    "amount": "1180.0000",
    "currency": "INR",
    "purchase_type": "cart_order",
    "purchase_id": "d15be666-7fd3-446b-93d8-25190f56c28d",
    "category": "refund_rejected"
  }
}
```

#### `refund_completed` (recorded)

```json
{
  "notification": {
    "title": "Refund completed",
    "body": "Your refund of INR 590.00 was sent to your original payment method."
  },
  "data": {
    "refund_id": "98f4804c-4ed2-4856-8626-6988663cacb2",
    "payment_id": "36efba88-d4a3-485a-9ae0-1b20c001d52d",
    "entity_type": "refund",
    "entity_id": "98f4804c-4ed2-4856-8626-6988663cacb2",
    "status": "completed",
    "amount": "590.0000",
    "currency": "INR",
    "purchase_type": "cart_order",
    "purchase_id": "29ad7228-fcf3-474f-be0b-9bcb7406898a",
    "destination": "original",
    "category": "refund_completed"
  }
}
```

#### `refund_escalated` (recorded)

```json
{
  "notification": {
    "title": "Refund is overdue",
    "body": "A refund of INR 100.00 is past its target time and is still not completed."
  },
  "data": {
    "refund_id": "abef98cb-feb2-43af-bd19-1aef59e6b90b",
    "payment_id": "428c0bd1-5c35-4acc-b6c6-00b0fae855e6",
    "entity_type": "refund",
    "entity_id": "abef98cb-feb2-43af-bd19-1aef59e6b90b",
    "status": "requested",
    "amount": "100.0000",
    "currency": "INR",
    "purchase_type": "cart_order",
    "purchase_id": "b6ef0833-877d-413f-ad6e-89c4778bc4b9",
    "sla_due_at": "2026-12-27T06:21:51.346065",
    "category": "refund_escalated"
  }
}
```

#### `settlement_completed` (recorded)

```json
{
  "notification": {
    "title": "Payout sent",
    "body": "Payout SET-2026-000001 of INR 880.00 was sent."
  },
  "data": {
    "settlement_id": "e949b9f0-c882-4d93-be8b-7a7611a58782",
    "entity_type": "settlement",
    "entity_id": "e949b9f0-c882-4d93-be8b-7a7611a58782",
    "reference": "SET-2026-000001",
    "net_amount": "880.0000",
    "currency": "INR",
    "payout_reference": "tr_1",
    "period_start": "2026-12-27T07:22:00.649163",
    "period_end": "2026-12-27T07:22:00.811909",
    "category": "settlement_completed"
  }
}
```

### Finance and platform alerts (admins)

#### `tax_rule_updated` (recorded)

```json
{
  "notification": {
    "title": "Tax rule updated",
    "body": "CA sales tax (US/California, 7.250000%) was created by Platform Root."
  },
  "data": {
    "rule_id": "2b1eca1a-1976-49b9-94db-8f7dfebf4d29",
    "entity_type": "tax_rule",
    "entity_id": "2b1eca1a-1976-49b9-94db-8f7dfebf4d29",
    "rule_key": "eb516257-5356-474c-b546-4eab5bf75eb7",
    "version": "1",
    "tax_type": "sales_tax",
    "name": "CA sales tax",
    "country": "US",
    "state": "California",
    "rate": "7.250000",
    "action": "created",
    "actor_name": "Platform Root",
    "category": "tax_rule_updated"
  }
}
```

#### `tax_provider_failure` (recorded)

```json
{
  "notification": {
    "title": "Tax provider failure",
    "body": "Stripe Tax failed (provider_unavailable): Stripe Tax had a problem"
  },
  "data": {
    "entity_type": "tax_provider",
    "entity_id": "stripe_tax",
    "event": "blocked",
    "error_code": "provider_unavailable",
    "purchase_type": "cart_order",
    "purchase_id": "d87ab42f-92b8-410a-9c3f-be37f9297610",
    "tenant_id": "8fdf0798-d45c-49d9-8bb1-a27e372a680c",
    "country": "US",
    "state": "CA",
    "mode": "test",
    "category": "tax_provider_failure"
  }
}
```

#### `tax_fallback_used` (recorded)

```json
{
  "notification": {
    "title": "Manual tax fallback used",
    "body": "Stripe Tax failed (timeout); the manual tax rules were used for a checkout in IN."
  },
  "data": {
    "entity_type": "tax_provider",
    "entity_id": "stripe_tax",
    "event": "fallback_used",
    "error_code": "timeout",
    "purchase_type": "cart_order",
    "purchase_id": "96566948-f33e-4ab4-91e3-0763ae5565cd",
    "tenant_id": "8fdf0798-d45c-49d9-8bb1-a27e372a680c",
    "country": "IN",
    "state": "Karnataka",
    "mode": "test",
    "category": "tax_fallback_used"
  }
}
```

#### `tax_registration_expiring` (recorded)

```json
{
  "notification": {
    "title": "Tax registration expiring",
    "body": "The gstin registration for IN expires on 2026-12-10 (-17 days)."
  },
  "data": {
    "entity_type": "tax_registration",
    "entity_id": "IN",
    "country": "IN",
    "type": "gstin",
    "valid_until": "2026-12-10",
    "days_left": "-17",
    "category": "tax_registration_expiring"
  }
}
```

#### `payment_gateway_connection_failed` (recorded)

```json
{
  "notification": {
    "title": "Payment gateway connection failed",
    "body": "test could not be reached. Customers may not be able to pay."
  },
  "data": {
    "entity_type": "payment_gateway",
    "entity_id": "test",
    "provider": "test",
    "status": "connection_failed",
    "previous_status": "unknown",
    "checked_at": "2026-12-27T07:22:58",
    "category": "payment_gateway_connection_failed"
  }
}
```

#### `payment_gateway_disconnected` (recorded)

```json
{
  "notification": {
    "title": "Payment gateway disconnected",
    "body": "test refused the connection or is not configured. Customers cannot pay until it is fixed."
  },
  "data": {
    "entity_type": "payment_gateway",
    "entity_id": "test",
    "provider": "test",
    "status": "disconnected",
    "previous_status": "connection_failed",
    "checked_at": "2026-12-27T07:22:58",
    "category": "payment_gateway_disconnected"
  }
}
```

#### `payment_gateway_restored` (recorded)

```json
{
  "notification": {
    "title": "Payment gateway working again",
    "body": "test is accepting payments again."
  },
  "data": {
    "entity_type": "payment_gateway",
    "entity_id": "test",
    "provider": "test",
    "status": "ok",
    "previous_status": "disconnected",
    "checked_at": "2026-12-27T07:22:58",
    "category": "payment_gateway_restored"
  }
}
```

#### `calendar_reconnect_needed` (from code)

```json
{
  "notification": {
    "title": "Reconnect your calendar",
    "body": "(text)"
  },
  "data": {
    "entity_type": "calendar_connection",
    "provider": "google_calendar",
    "tenant_id": "66666666-6666-4666-8666-666666666666",
    "category": "calendar_reconnect_needed"
  }
}
```

#### `calendar_event_missing` (from code)

```json
{
  "notification": {
    "title": "Calendar event deleted externally",
    "body": "(text)"
  },
  "data": {
    "entity_type": "calendar_sync_item",
    "item_id": "11111111-1111-4111-8111-111111111111",
    "resource_type": "service_booking",
    "resource_id": "22222222-2222-4222-8222-222222222222",
    "tenant_id": "66666666-6666-4666-8666-666666666666",
    "category": "calendar_event_missing"
  }
}
```

#### `calendar_sync_failed` (from code)

```json
{
  "notification": {
    "title": "Calendar synchronization failed",
    "body": "(text)"
  },
  "data": {
    "entity_type": "calendar_sync_item",
    "item_id": "11111111-1111-4111-8111-111111111111",
    "resource_type": "service_booking",
    "resource_id": "22222222-2222-4222-8222-222222222222",
    "error": "provider_error",
    "tenant_id": "66666666-6666-4666-8666-666666666666",
    "category": "calendar_sync_failed"
  }
}
```

### Event registrations and reminders (no `category` in the push, see the warnings)

#### `booking_confirmed` (from code)

```json
{
  "notification": {
    "title": "Registration Confirmed: (event)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "registration_id": "22222222-2222-4222-8222-222222222222",
    "qr_code": "(the entry code)"
  }
}
```

#### `event_cancelled` (from code)

```json
{
  "notification": {
    "title": "Registration Cancelled / Event Cancelled: (event)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "registration_id": "22222222-2222-4222-8222-222222222222",
    "cancelled_by": "merchant"
  }
}
```

#### `event_reminder` (from code)

```json
{
  "notification": {
    "title": "Reminder: (event) tomorrow",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "registration_id": "22222222-2222-4222-8222-222222222222",
    "placement": "top"
  }
}
```

#### `event_schedule_change` (from code)

```json
{
  "notification": {
    "title": "Update: (event) schedule changed",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "changes": "{'venue': 'Hall B'}",
    "registration_id": "22222222-2222-4222-8222-222222222222"
  }
}
```

#### `event_announcement` (from code)

```json
{
  "notification": {
    "title": "(announcement title)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "registration_id": "22222222-2222-4222-8222-222222222222"
  }
}
```

#### `event_waitlist_offer` (from code)

```json
{
  "notification": {
    "title": "Spot Available!",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "waitlist_id": "33333333-3333-4333-8333-333333333333"
  }
}
```

#### `payment_success` (from code)

```json
{
  "notification": {
    "title": "Payment Confirmed: (event)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "order_id": "44444444-4444-4444-8444-444444444444",
    "amount": "2000"
  }
}
```

#### `payment_failed (event)` (from code)

```json
{
  "notification": {
    "title": "Payment Failed: (event)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "order_id": "44444444-4444-4444-8444-444444444444",
    "placement": "top"
  }
}
```

#### `refund_status` (from code)

```json
{
  "notification": {
    "title": "Refund (status): (event)",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "status": "approved",
    "id": "44444444-4444-4444-8444-444444444444"
  }
}
```

### Event discussion and feedback

#### `event_discussion_announcement` (recorded)

```json
{
  "notification": {
    "title": "New announcement",
    "body": "New announcement in your event discussion."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "2fb44a4c-54e7-436e-bda2-8b4cbbbbfbf4",
    "event_id": "2fb44a4c-54e7-436e-bda2-8b4cbbbbfbf4",
    "event_name": "Health Harmony Summit",
    "message_id": "dcc0b189-885f-4c05-8335-3a55fabcee3c",
    "status": "published",
    "occurred_at": "2026-12-27T07:20:55Z",
    "deep_link": "/events/2fb44a4c-54e7-436e-bda2-8b4cbbbbfbf4/discussion?message=dcc0b189-885f-4c05-8335-3a55fabcee3c",
    "author_name": "Anita Admin",
    "category": "event_discussion_announcement"
  }
}
```

#### `event_discussion_reply` (recorded)

```json
{
  "notification": {
    "title": "New reply",
    "body": "Someone replied to your discussion message."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "b292b612-16aa-4c36-9d40-3973489c18ea",
    "event_id": "b292b612-16aa-4c36-9d40-3973489c18ea",
    "event_name": "Health Harmony Summit",
    "message_id": "adbd3982-06fd-4851-b383-2efbf5dfb028",
    "parent_id": "c3250890-60b0-488d-af00-e20a2d63443c",
    "status": "published",
    "occurred_at": "2026-12-27T07:20:48Z",
    "deep_link": "/events/b292b612-16aa-4c36-9d40-3973489c18ea/discussion?message=adbd3982-06fd-4851-b383-2efbf5dfb028",
    "author_name": "Ravi",
    "category": "event_discussion_reply"
  }
}
```

#### `event_discussion_reply_nudge` (recorded)

```json
{
  "notification": {
    "title": "Unread reply",
    "body": "You have an unread reply in your event discussion."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "4ee10e77-7227-460d-8b07-052ef79d01ba",
    "event_id": "4ee10e77-7227-460d-8b07-052ef79d01ba",
    "event_name": "Health Harmony Summit",
    "message_id": "5efb38cc-7c1e-45e2-b606-c14019b0c055",
    "parent_id": "e287d1c2-6766-4a17-8f0e-5d1121c3ca5d",
    "status": "published",
    "occurred_at": "2026-12-27T07:20:55Z",
    "deep_link": "/events/4ee10e77-7227-460d-8b07-052ef79d01ba/discussion?message=5efb38cc-7c1e-45e2-b606-c14019b0c055",
    "nudge": "True",
    "category": "event_discussion_reply_nudge"
  }
}
```

#### `event_discussion_flagged` (recorded)

```json
{
  "notification": {
    "title": "Discussion message to review",
    "body": "A discussion message requires your review."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "fe3b93d7-dfe5-4fa7-b835-095fce7bde18",
    "event_id": "fe3b93d7-dfe5-4fa7-b835-095fce7bde18",
    "event_name": "Health Harmony Summit",
    "message_id": "c7c93966-42f3-4b7c-a8ae-353a9e6d39aa",
    "status": "pending_review",
    "occurred_at": "2026-12-27T07:20:49Z",
    "deep_link": "/enterprise/events/fe3b93d7-dfe5-4fa7-b835-095fce7bde18/discussion/flagged?message=c7c93966-42f3-4b7c-a8ae-353a9e6d39aa",
    "author_name": "Priya",
    "is_appeal": "False",
    "category": "event_discussion_flagged"
  }
}
```

#### `event_discussion_pending_review` (recorded)

```json
{
  "notification": {
    "title": "Discussion messages waiting for review",
    "body": "You have 2 flagged discussion messages waiting for review."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "c404a01f-bfaf-45ea-ab40-7eb6a524eada",
    "event_id": "c404a01f-bfaf-45ea-ab40-7eb6a524eada",
    "event_name": "Health Harmony Summit",
    "status": "pending_review",
    "occurred_at": "2026-12-27T07:20:56Z",
    "deep_link": "/enterprise/events/c404a01f-bfaf-45ea-ab40-7eb6a524eada/discussion/flagged",
    "pending_count": "2",
    "nudge": "True",
    "category": "event_discussion_pending_review"
  }
}
```

#### `event_discussion_approved` (recorded)

```json
{
  "notification": {
    "title": "Message approved",
    "body": "Your discussion message has been approved."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "fe3b93d7-dfe5-4fa7-b835-095fce7bde18",
    "event_id": "fe3b93d7-dfe5-4fa7-b835-095fce7bde18",
    "event_name": "Health Harmony Summit",
    "message_id": "c7c93966-42f3-4b7c-a8ae-353a9e6d39aa",
    "status": "published",
    "occurred_at": "2026-12-27T07:20:50Z",
    "deep_link": "/events/fe3b93d7-dfe5-4fa7-b835-095fce7bde18/discussion?message=c7c93966-42f3-4b7c-a8ae-353a9e6d39aa",
    "category": "event_discussion_approved"
  }
}
```

#### `event_discussion_deleted` (recorded)

```json
{
  "notification": {
    "title": "Message not approved",
    "body": "Your discussion message was not approved."
  },
  "data": {
    "entity_type": "event",
    "entity_id": "3629ffab-b04b-4cfb-b5f1-f3b866359f99",
    "event_id": "3629ffab-b04b-4cfb-b5f1-f3b866359f99",
    "event_name": "Health Harmony Summit",
    "message_id": "6367e760-fcfe-4620-bdb1-f922bf41f4e5",
    "status": "deleted",
    "occurred_at": "2026-12-27T07:20:50Z",
    "deep_link": "/events/3629ffab-b04b-4cfb-b5f1-f3b866359f99/discussion?message=6367e760-fcfe-4620-bdb1-f922bf41f4e5",
    "category": "event_discussion_deleted"
  }
}
```

#### `event_feedback_submitted` (recorded)

```json
{
  "notification": {
    "title": "New event feedback",
    "body": "asha sent feedback on \"Wellness Summit\"."
  },
  "data": {
    "event_id": "2a4d0d3f-8318-4051-9335-561e256a1320",
    "item_id": "2a4d0d3f-8318-4051-9335-561e256a1320",
    "entity_type": "event",
    "entity_id": "2a4d0d3f-8318-4051-9335-561e256a1320",
    "event_title": "Wellness Summit",
    "item_name": "Wellness Summit",
    "feedback_id": "1dd2dbf5-bcdb-4977-8163-00422a2e91d9",
    "attendee_name": "asha",
    "rating": "5",
    "form_id": "post-event",
    "submitted_at": "2026-12-27T07:21:42.945910",
    "category": "event_feedback_submitted"
  }
}
```

### Training

#### `training_new` (recorded)

```json
{
  "notification": {
    "title": "New Training: X",
    "body": "m"
  },
  "data": {
    "training_id": "t1",
    "category": "training_new"
  }
}
```

#### `training_enrolment_confirmation` (recorded)

```json
{
  "notification": {
    "title": "Enrolment Pending: Ergonomics 101",
    "body": "Hi Asha, your enrolment in Ergonomics 101 is awaiting admin approval."
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "status": "pending_approval",
    "enrolment_id": "6024093d-e197-4e72-9fe0-2d9a8d4eeb49",
    "category": "training_enrolment_confirmation"
  }
}
```

#### `training_enrollment_accepted` (recorded)

```json
{
  "notification": {
    "title": "Enrollment accepted",
    "body": "Your enrollment in \"Ergonomics 101\" was accepted."
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "entity_type": "training",
    "entity_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "enrollment_id": "6024093d-e197-4e72-9fe0-2d9a8d4eeb49",
    "status": "enrolled",
    "category": "training_enrollment_accepted"
  }
}
```

#### `training_enrollment_rejected` (recorded)

```json
{
  "notification": {
    "title": "Enrollment rejected",
    "body": "Your enrollment in \"Ergonomics 101\" was not accepted."
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "entity_type": "training",
    "entity_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "enrollment_id": "6024093d-e197-4e72-9fe0-2d9a8d4eeb49",
    "status": "rejected",
    "category": "training_enrollment_rejected"
  }
}
```

#### `enrolment_cancelled` (recorded)

```json
{
  "notification": {
    "title": "Enrolment Cancelled: Ergonomics 101",
    "body": "Hi Asha, your enrolment in Ergonomics 101 has been cancelled."
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "status": "cancelled",
    "enrolment_id": "6024093d-e197-4e72-9fe0-2d9a8d4eeb49",
    "category": "enrolment_cancelled"
  }
}
```

#### `training_announcement` (recorded)

```json
{
  "notification": {
    "title": "Venue change",
    "body": "Room B"
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "announcement_id": "an1",
    "category": "training_announcement"
  }
}
```

#### `training_answer` (recorded)

```json
{
  "notification": {
    "title": "Your question was answered: Ergonomics 101",
    "body": "Your question in Ergonomics 101 has been answered: Yes"
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "discussion_id": "d1",
    "category": "training_answer"
  }
}
```

#### `training_reminder` (recorded)

```json
{
  "notification": {
    "title": "Reminder: Ergonomics 101 starts tomorrow",
    "body": "Hi Asha, …"
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "kind": "reminder_day_before",
    "date": "2026-10-10",
    "category": "training_reminder",
    "placement": "top"
  }
}
```

#### `training_final_day` (from code)

```json
{
  "notification": {
    "title": "Final day: (title)",
    "body": "(text)"
  },
  "data": {
    "training_id": "11111111-1111-4111-8111-111111111111",
    "kind": "final_day",
    "date": "2027-01-20",
    "category": "training_final_day"
  }
}
```

#### `training_deadline_reminder` (from code)

```json
{
  "notification": {
    "title": "Hurry up! Complete your training before the deadline",
    "body": "(text)"
  },
  "data": {
    "training_id": "11111111-1111-4111-8111-111111111111",
    "kind": "deadline_3d",
    "date": "2027-01-20",
    "days_left": "3",
    "deadline_source": "training",
    "percent_complete": "40",
    "placement": "top",
    "category": "training_deadline_reminder"
  }
}
```

#### `training_certificate` (recorded)

```json
{
  "notification": {
    "title": "Certificate Earned: Ergonomics 101",
    "body": "Congratulations Asha! You have completed Ergonomics 101. Your certificate is ready — open the training to download it."
  },
  "data": {
    "training_id": "5a5a5a5a-1111-4222-8333-444455556666",
    "certificate_url": "/api/v1/trainings/5a5a5a5a-1111-4222-8333-444455556666/certificate.pdf?participant_email=a@example.com",
    "category": "training_certificate"
  }
}
```

#### `training_enrollment_requested` (recorded)

```json
{
  "notification": {
    "title": "New enrollment application",
    "body": "Lena applied to enroll in \"Ergonomics 101\"."
  },
  "data": {
    "training_id": "e5e91e1b-a2ef-4de4-93fb-9b2889e80614",
    "entity_type": "training",
    "entity_id": "e5e91e1b-a2ef-4de4-93fb-9b2889e80614",
    "enrollment_id": "1281d8a7-c063-449f-bf35-5a075b260187",
    "status": "enrolled",
    "training_name": "Ergonomics 101",
    "learner_name": "Lena",
    "learner_id": "143e5971-9932-4c72-b170-9c1fcfeabb09",
    "source": "application",
    "category": "training_enrollment_requested"
  }
}
```

#### `training_enrolled` (recorded)

```json
{
  "notification": {
    "title": "New enrollment",
    "body": "A learner enrolled in \"Ergonomics 101\"."
  },
  "data": {
    "training_id": "e5e91e1b-a2ef-4de4-93fb-9b2889e80614",
    "entity_type": "training",
    "entity_id": "e5e91e1b-a2ef-4de4-93fb-9b2889e80614",
    "enrollment_id": "1281d8a7-c063-449f-bf35-5a075b260187",
    "status": "enrolled",
    "category": "training_enrolled"
  }
}
```

#### `training_question_posted` (recorded)

```json
{
  "notification": {
    "title": "New question in a training discussion",
    "body": "Lena asked in \"Training a\": How do I reset my password?"
  },
  "data": {
    "training_id": "5d33eaeb-ac9c-4ad3-be31-958479da5b1e",
    "entity_type": "training",
    "entity_id": "5d33eaeb-ac9c-4ad3-be31-958479da5b1e",
    "discussion_id": "3f771d2b-a81a-490e-ae0a-0cf73860dc88",
    "training_name": "Training a",
    "learner_name": "Lena",
    "learner_id": "0a8ad7dd-1273-494a-ac7d-4efcb9100254",
    "category": "training_question_posted"
  }
}
```

#### `training_submitted` (recorded)

```json
{
  "notification": {
    "title": "Training submitted for approval",
    "body": "\"Ergonomics 101\" was submitted for approval."
  },
  "data": {
    "training_id": "9676c428-afed-445c-be97-4a8a33b9f2e4",
    "entity_type": "training",
    "entity_id": "9676c428-afed-445c-be97-4a8a33b9f2e4",
    "status": "pending_approval",
    "category": "training_submitted"
  }
}
```

#### `training_approved` (recorded)

```json
{
  "notification": {
    "title": "Training approved",
    "body": "\"Ergonomics 101\" has been approved."
  },
  "data": {
    "training_id": "0c890470-fb47-4321-8f16-71b65f0e5563",
    "entity_type": "training",
    "entity_id": "0c890470-fb47-4321-8f16-71b65f0e5563",
    "status": "approved",
    "category": "training_approved"
  }
}
```

#### `training_rejected` (recorded)

```json
{
  "notification": {
    "title": "Training rejected",
    "body": "\"Ergonomics 101\" has been rejected."
  },
  "data": {
    "training_id": "d1442cbc-158c-4903-a33f-e848aa4b7572",
    "entity_type": "training",
    "entity_id": "d1442cbc-158c-4903-a33f-e848aa4b7572",
    "status": "rejected",
    "category": "training_rejected"
  }
}
```

#### `training_changes_requested` (recorded)

```json
{
  "notification": {
    "title": "Training changes requested",
    "body": "Changes were requested for \"Ergonomics 101\"."
  },
  "data": {
    "training_id": "a76c364b-1d94-4260-94a0-c3226da42be3",
    "entity_type": "training",
    "entity_id": "a76c364b-1d94-4260-94a0-c3226da42be3",
    "status": "needs_revision",
    "category": "training_changes_requested"
  }
}
```

### eBooks

#### `ebook_submitted` (recorded)

```json
{
  "notification": {
    "title": "eBook waiting for approval",
    "body": "The eBook \"Nutrition basics\" in \"Nutrition 101\" was sent for approval."
  },
  "data": {
    "ebook_id": "4ed40430-27c3-410a-8276-51666056d904",
    "entity_type": "ebook",
    "entity_id": "4ed40430-27c3-410a-8276-51666056d904",
    "training_id": "6ac5a3b5-4bba-4860-a603-efa2995f4b8f",
    "section_id": "sec-1",
    "lesson_id": "les-ebook",
    "lesson_title": "Nutrition basics",
    "training_title": "Nutrition 101",
    "status": "pending_approval",
    "version": "1",
    "category": "ebook_submitted"
  }
}
```

#### `ebook_approved` (recorded)

```json
{
  "notification": {
    "title": "eBook approved",
    "body": "The eBook \"Nutrition basics\" in \"Nutrition 101\" was approved and is now live for learners."
  },
  "data": {
    "ebook_id": "1781f538-cfe3-4d4c-a909-cdad062a1a3d",
    "entity_type": "ebook",
    "entity_id": "1781f538-cfe3-4d4c-a909-cdad062a1a3d",
    "training_id": "773a788e-25af-473c-8777-99621cf0c6c7",
    "section_id": "sec-1",
    "lesson_id": "les-ebook",
    "lesson_title": "Nutrition basics",
    "training_title": "Nutrition 101",
    "status": "approved",
    "version": "1",
    "published": "True",
    "category": "ebook_approved"
  }
}
```

#### `ebook_changes_requested` (recorded)

```json
{
  "notification": {
    "title": "Changes requested on your eBook",
    "body": "Changes were requested on the eBook \"Nutrition basics\" in \"Nutrition 101\"."
  },
  "data": {
    "ebook_id": "435bd865-74b2-4dc7-98cf-0e8f34286c1a",
    "entity_type": "ebook",
    "entity_id": "435bd865-74b2-4dc7-98cf-0e8f34286c1a",
    "training_id": "eaf4a414-d747-4e8b-82cb-0c5d619d9a64",
    "section_id": "sec-1",
    "lesson_id": "les-ebook",
    "lesson_title": "Nutrition basics",
    "training_title": "Nutrition 101",
    "status": "changes_requested",
    "version": "1",
    "category": "ebook_changes_requested"
  }
}
```

### Blog and news

#### `blog_post_submitted` (recorded)

```json
{
  "notification": {
    "title": "New post waiting for approval",
    "body": "Calm Clinic sent the blog post \"Five calm habits\" for approval."
  },
  "data": {
    "post_id": "d37d49fd-5c81-40db-8479-feb2a7297a84",
    "entity_type": "blog_post",
    "entity_id": "d37d49fd-5c81-40db-8479-feb2a7297a84",
    "kind": "blog",
    "post_type": "blog",
    "title": "Five calm habits",
    "slug": "five-calm-habits",
    "status": "pending_approval",
    "business_name": "Calm Clinic",
    "enterprise_id": "f34345a6-ce3c-4c95-a15a-0d9af8d1fa6c",
    "tenant_id": "e89e2c29-846d-4124-934c-4412bd9b8b53",
    "author_id": "95946063-5b84-4227-a3fe-946f86fced38",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:13Z",
    "deep_link": "/admin/cms/posts/d37d49fd-5c81-40db-8479-feb2a7297a84",
    "is_edit": "False",
    "category": "blog_post_submitted"
  }
}
```

#### `blog_post_approved` (recorded)

```json
{
  "notification": {
    "title": "Post approved",
    "body": "Your post \"Five calm habits\" was approved and is now live."
  },
  "data": {
    "post_id": "d37d49fd-5c81-40db-8479-feb2a7297a84",
    "entity_type": "blog_post",
    "entity_id": "d37d49fd-5c81-40db-8479-feb2a7297a84",
    "kind": "blog",
    "post_type": "blog",
    "title": "Five calm habits",
    "slug": "five-calm-habits",
    "status": "published",
    "business_name": "Calm Clinic",
    "enterprise_id": "f34345a6-ce3c-4c95-a15a-0d9af8d1fa6c",
    "tenant_id": "e89e2c29-846d-4124-934c-4412bd9b8b53",
    "author_id": "95946063-5b84-4227-a3fe-946f86fced38",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:13Z",
    "deep_link": "/enterprise/cms/posts/d37d49fd-5c81-40db-8479-feb2a7297a84",
    "category": "blog_post_approved"
  }
}
```

#### `blog_post_published` (recorded)

```json
{
  "notification": {
    "title": "Post published",
    "body": "Your post \"Notify me\" was published."
  },
  "data": {
    "post_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "entity_type": "blog_post",
    "entity_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "kind": "blog",
    "post_type": "blog",
    "title": "Notify me",
    "slug": "notify-me",
    "status": "published",
    "business_name": "Calm Clinic",
    "enterprise_id": "2c8b741d-d88f-46ba-b5fc-1d834d432d95",
    "tenant_id": "11cf67a6-3a07-4bc3-b356-3a659d30c655",
    "author_id": "fd227951-fe60-4c47-b2ca-da3087f0d218",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:27Z",
    "deep_link": "/enterprise/cms/posts/a671ecf7-c6ad-4217-b711-26d064a85e20",
    "category": "blog_post_published"
  }
}
```

#### `blog_post_changes_requested` (recorded)

```json
{
  "notification": {
    "title": "Changes requested",
    "body": "Changes were requested on your post \"Notify me\"."
  },
  "data": {
    "post_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "entity_type": "blog_post",
    "entity_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "kind": "blog",
    "post_type": "blog",
    "title": "Notify me",
    "slug": "notify-me",
    "status": "changes_requested",
    "business_name": "Calm Clinic",
    "enterprise_id": "2c8b741d-d88f-46ba-b5fc-1d834d432d95",
    "tenant_id": "11cf67a6-3a07-4bc3-b356-3a659d30c655",
    "author_id": "fd227951-fe60-4c47-b2ca-da3087f0d218",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:26Z",
    "deep_link": "/enterprise/cms/posts/a671ecf7-c6ad-4217-b711-26d064a85e20",
    "category": "blog_post_changes_requested"
  }
}
```

#### `blog_post_rejected` (recorded)

```json
{
  "notification": {
    "title": "Post not approved",
    "body": "Your post \"Notify me\" was not approved."
  },
  "data": {
    "post_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "entity_type": "blog_post",
    "entity_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "kind": "blog",
    "post_type": "blog",
    "title": "Notify me",
    "slug": "notify-me",
    "status": "rejected",
    "business_name": "Calm Clinic",
    "enterprise_id": "2c8b741d-d88f-46ba-b5fc-1d834d432d95",
    "tenant_id": "11cf67a6-3a07-4bc3-b356-3a659d30c655",
    "author_id": "fd227951-fe60-4c47-b2ca-da3087f0d218",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:26Z",
    "deep_link": "/enterprise/cms/posts/a671ecf7-c6ad-4217-b711-26d064a85e20",
    "category": "blog_post_rejected"
  }
}
```

#### `blog_post_unpublished` (recorded)

```json
{
  "notification": {
    "title": "Post taken down",
    "body": "Your post \"Another habit 1\" was taken down."
  },
  "data": {
    "post_id": "188442de-97da-4d5f-ab0a-b28ded0bbf16",
    "entity_type": "blog_post",
    "entity_id": "188442de-97da-4d5f-ab0a-b28ded0bbf16",
    "kind": "blog",
    "post_type": "blog",
    "title": "Another habit 1",
    "slug": "another-habit-1",
    "status": "unpublished",
    "business_name": "Calm Clinic",
    "enterprise_id": "48c08913-9070-43d4-96a0-2186625e257a",
    "tenant_id": "e89e2c29-846d-4124-934c-4412bd9b8b53",
    "author_id": "cf9a160c-c0ff-4670-8fd0-806ad5251a7b",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:15Z",
    "deep_link": "/enterprise/cms/posts/188442de-97da-4d5f-ab0a-b28ded0bbf16",
    "category": "blog_post_unpublished"
  }
}
```

#### `blog_post_deleted` (recorded)

```json
{
  "notification": {
    "title": "Post deleted",
    "body": "Your post \"Notify me\" was deleted."
  },
  "data": {
    "post_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "entity_type": "blog_post",
    "entity_id": "a671ecf7-c6ad-4217-b711-26d064a85e20",
    "kind": "blog",
    "post_type": "blog",
    "title": "Notify me",
    "slug": "notify-me",
    "status": "deleted",
    "business_name": "Calm Clinic",
    "enterprise_id": "2c8b741d-d88f-46ba-b5fc-1d834d432d95",
    "tenant_id": "11cf67a6-3a07-4bc3-b356-3a659d30c655",
    "author_id": "fd227951-fe60-4c47-b2ca-da3087f0d218",
    "author_name": "Asha Merchant",
    "occurred_at": "2026-12-27T07:20:27Z",
    "deep_link": "/enterprise/cms/posts/a671ecf7-c6ad-4217-b711-26d064a85e20",
    "category": "blog_post_deleted"
  }
}
```

#### `blog_comment_removed` (recorded)

```json
{
  "notification": {
    "title": "Comment removed",
    "body": "Your comment on a blog was removed because it goes against our community guidelines."
  },
  "data": {
    "category": "blog_comment_removed",
    "entity_type": "blog_comment",
    "entity_id": "f047784a-5556-4a59-af91-50bba7c6fd39",
    "comment_id": "f047784a-5556-4a59-af91-50bba7c6fd39",
    "post_id": "979052e8-0180-4ce7-90fc-791595a3638c",
    "post_slug": "five-calm-habits",
    "status": "removed_by_ai"
  }
}
```

#### `blog_comment_restored` (recorded)

```json
{
  "notification": {
    "title": "Comment restored",
    "body": "Your comment was reviewed and is visible again."
  },
  "data": {
    "category": "blog_comment_restored",
    "entity_type": "blog_comment",
    "entity_id": "38390bc1-1334-41e3-ba33-1f6bdab3ee8d",
    "comment_id": "38390bc1-1334-41e3-ba33-1f6bdab3ee8d",
    "post_id": "01108e84-3839-4fa8-8be9-066a0559e836",
    "post_slug": "five-calm-habits",
    "status": "published"
  }
}
```

#### `blog_comment_review_requested` (recorded)

```json
{
  "notification": {
    "title": "Comment review requested",
    "body": "An Enterprise Admin asked you to look at a comment the AI removed."
  },
  "data": {
    "category": "blog_comment_review_requested",
    "entity_type": "blog_comment",
    "entity_id": "d0754b7a-391e-4139-ab6d-23c56f992590",
    "comment_id": "d0754b7a-391e-4139-ab6d-23c56f992590",
    "post_id": "788a1f6e-5cd6-438d-b980-820899570fb6",
    "post_slug": "five-calm-habits",
    "status": "removed_by_ai"
  }
}
```

### Reviews (training, product, service, event)

#### `review_submitted` (recorded)

```json
{
  "notification": {
    "title": "New review",
    "body": "5 stars review was posted on \"Training a\"."
  },
  "data": {
    "training_id": "be254812-70a0-4917-9b71-11c492232ecd",
    "entity_type": "training",
    "entity_id": "be254812-70a0-4917-9b71-11c492232ecd",
    "item_id": "be254812-70a0-4917-9b71-11c492232ecd",
    "item_name": "Training a",
    "review_id": "c464678f-1310-46e6-b4f3-460c0158f9ae",
    "rating": "5",
    "status": "pending",
    "learner_name": "Learner a",
    "resubmitted": "False",
    "category": "review_submitted"
  }
}
```

#### `review_approved` (recorded)

```json
{
  "notification": {
    "title": "Review approved",
    "body": "Your review of \"Product a\" was approved and is now visible."
  },
  "data": {
    "product_id": "2181eb22-a205-4072-899d-ad6bc24f6939",
    "entity_type": "product",
    "entity_id": "2181eb22-a205-4072-899d-ad6bc24f6939",
    "review_id": "bc49659a-f82f-4693-af09-0d1095ec908c",
    "status": "approved",
    "category": "review_approved"
  }
}
```

#### `review_pending` (recorded)

```json
{
  "notification": {
    "title": "Review waiting for approval",
    "body": "Your review of \"Training a\" is waiting for approval and is hidden for now."
  },
  "data": {
    "training_id": "b576d969-dac6-462c-84c6-0637459ead93",
    "entity_type": "training",
    "entity_id": "b576d969-dac6-462c-84c6-0637459ead93",
    "review_id": "35f40657-cd00-44bb-ae71-d97b73fd83c6",
    "status": "pending",
    "category": "review_pending"
  }
}
```

#### `review_rejected` (recorded)

```json
{
  "notification": {
    "title": "Review not approved",
    "body": "Your review of \"Product a\" was not approved."
  },
  "data": {
    "product_id": "f49d7be8-9ac0-4aae-a97f-fb24c6667259",
    "entity_type": "product",
    "entity_id": "f49d7be8-9ac0-4aae-a97f-fb24c6667259",
    "review_id": "a6e5efb4-4114-4607-8ba2-e63af40ff5d9",
    "status": "rejected",
    "category": "review_rejected"
  }
}
```

#### `review_deleted` (recorded)

```json
{
  "notification": {
    "title": "Review deleted",
    "body": "Your review of \"Training a\" was deleted by an administrator."
  },
  "data": {
    "training_id": "aa51cdb5-a406-4ae1-aae5-7fca2c3b455b",
    "entity_type": "training",
    "entity_id": "aa51cdb5-a406-4ae1-aae5-7fca2c3b455b",
    "item_id": "aa51cdb5-a406-4ae1-aae5-7fca2c3b455b",
    "item_name": "Training a",
    "review_id": "8e368f50-f1d0-440d-945d-5ba32c76561f",
    "status": "deleted",
    "new_status": "deleted",
    "action": "deleted",
    "recipient": "author",
    "category": "review_deleted"
  }
}
```

### Meetings (Zoom, Meet, Teams)

#### `meeting_link_added` (from code)

```json
{
  "notification": {
    "title": "Your meeting link is ready",
    "body": "(text)"
  },
  "data": {
    "event_id": "11111111-1111-4111-8111-111111111111",
    "category": "meeting_link_added"
  }
}
```

#### `meeting_link_changed` (from code)

```json
{
  "notification": {
    "title": "The meeting link changed",
    "body": "(text)"
  },
  "data": {
    "training_id": "11111111-1111-4111-8111-111111111111",
    "category": "meeting_link_changed"
  }
}
```

#### `meeting_link_failed` (from code)

```json
{
  "notification": {
    "title": "Meeting link not created",
    "body": "(text)"
  },
  "data": {
    "resource_type": "event",
    "resource_id": "11111111-1111-4111-8111-111111111111",
    "provider": "zoom",
    "category": "meeting_link_failed"
  }
}
```

#### `meeting_reconnect_needed` (from code)

```json
{
  "notification": {
    "title": "Reconnect (provider)",
    "body": "(text)"
  },
  "data": {
    "provider": "zoom",
    "category": "meeting_reconnect_needed"
  }
}
```

#### `meeting_provider_disabled` (from code)

```json
{
  "notification": {
    "title": "(provider) was switched off",
    "body": "(text)"
  },
  "data": {
    "provider": "zoom",
    "category": "meeting_provider_disabled"
  }
}
```

### Provider onboarding

#### `provider_application_submitted` (recorded)

```json
{
  "notification": {
    "title": "Application received",
    "body": "Your provider application was received and is waiting for review."
  },
  "data": {
    "category": "provider_application_submitted",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_changes_requested` (recorded)

```json
{
  "notification": {
    "title": "Changes requested",
    "body": "The reviewer asked for changes to your provider application. Open it to see what is needed."
  },
  "data": {
    "category": "provider_application_changes_requested",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_approved` (recorded)

```json
{
  "notification": {
    "title": "Application approved",
    "body": "Your provider application was approved."
  },
  "data": {
    "category": "provider_application_approved",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_rejected` (from code)

```json
{
  "notification": {
    "title": "Application not approved",
    "body": "(text)"
  },
  "data": {
    "category": "provider_application_rejected",
    "entity_type": "provider_application",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "application_id": "11111111-1111-4111-8111-111111111111",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_suspended` (recorded)

```json
{
  "notification": {
    "title": "Account suspended",
    "body": "Your provider account was suspended. Open your application to see why."
  },
  "data": {
    "category": "provider_application_suspended",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_reinstated` (recorded)

```json
{
  "notification": {
    "title": "Account reinstated",
    "body": "Your provider account was reinstated."
  },
  "data": {
    "category": "provider_application_reinstated",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_application_queued` (recorded)

```json
{
  "notification": {
    "title": "New provider application",
    "body": "A provider application is waiting for review."
  },
  "data": {
    "category": "provider_application_queued",
    "entity_type": "provider_application",
    "entity_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "application_id": "4dbaf597-75b1-43a1-bc8a-c86599a01b22",
    "deep_link": "/admin/provider-applications/4dbaf597-75b1-43a1-bc8a-c86599a01b22"
  }
}
```

#### `provider_portal_access_ready` (from code)

```json
{
  "notification": {
    "title": "Enterprise Admin access",
    "body": "(text)"
  },
  "data": {
    "category": "provider_portal_access_ready",
    "entity_type": "provider_application",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "application_id": "11111111-1111-4111-8111-111111111111",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_portal_access_failed` (from code)

```json
{
  "notification": {
    "title": "Provider has no portal access",
    "body": "(text)"
  },
  "data": {
    "category": "provider_portal_access_failed",
    "entity_type": "provider_application",
    "entity_id": "11111111-1111-4111-8111-111111111111",
    "application_id": "11111111-1111-4111-8111-111111111111",
    "deep_link": "/admin/provider-applications/11111111-1111-4111-8111-111111111111"
  }
}
```

#### `provider_credential_expiring` (recorded)

```json
{
  "notification": {
    "title": "Expiring soon",
    "body": "Your professional registration expires in 30 days. Send the renewed one to keep your account in good standing."
  },
  "data": {
    "category": "provider_credential_expiring",
    "entity_type": "provider_application",
    "entity_id": "ca4fd82d-52dc-4124-bb87-eceb9ed15794",
    "application_id": "ca4fd82d-52dc-4124-bb87-eceb9ed15794",
    "deep_link": "/provider/application"
  }
}
```

#### `provider_credential_expiring_admin` (recorded)

```json
{
  "notification": {
    "title": "A provider's document is expiring",
    "body": "An individual provider's professional registration expires in 30 days. Open the application to follow up."
  },
  "data": {
    "category": "provider_credential_expiring_admin",
    "entity_type": "provider_application",
    "entity_id": "ca4fd82d-52dc-4124-bb87-eceb9ed15794",
    "application_id": "ca4fd82d-52dc-4124-bb87-eceb9ed15794",
    "deep_link": "/admin/provider-applications/ca4fd82d-52dc-4124-bb87-eceb9ed15794"
  }
}
```

### Feedback prompts (no `category` in the push)

#### `feedback` (recorded)

```json
{
  "notification": {
    "title": "How was your appointment?",
    "body": "One tap is enough"
  },
  "data": {
    "placement": "bottom",
    "action": "{'type': 'feedback_prompt', 'template': 'after_visit', 'related_type': 'service_booking', 'related_id': 'f5251a01-8eeb-4d26-b512-4615b995a33e'}"
  }
}
```
