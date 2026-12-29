from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings

# Project root (directory that contains `app/`), independent of process CWD.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    ENVIRONMENT: Literal["development", "production"] = "development"
    # Root logger level. Nothing in this app calls logging.basicConfig, so
    # without this, Python's root logger defaults to WARNING and every
    # logger.info(...) call anywhere in the codebase is silently dropped —
    # including diagnostic logging added specifically to debug production
    # issues. Override via env var if a deployment wants less verbosity.
    LOG_LEVEL: str = "INFO"
    DATABASE_URL: str
    DATABASE_SSL_MODE: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] | None = None
    DATABASE_SSL_ROOT_CERT: str = ""
    AUTO_CREATE_TABLES: bool = True
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    CHAT_TOKEN_EXPIRE_SECONDS: int = 300
    FRONTEND_URL: str = "http://localhost:3000"
    CORS_ORIGINS: str = "http://localhost:3000"
    # --- after a calendar / meeting OAuth sign-in the browser returns to FRONTEND_URL + one of these paths (the result is appended to the query).
    CALENDAR_OAUTH_RETURN_PATH: str = "/admin/settings?tab=calendar"
    MEETING_OAUTH_RETURN_PATH: str = "/settings/meetings"
    # Other frontends that may be returned to when the connection was started from them (comma list of exact origins, e.g.
    # "http://localhost:3000" on a shared staging API). Empty: always FRONTEND_URL.
    OAUTH_RETURN_ORIGINS: str = ""
    # Allow browser requests from localhost (any port) for local frontend dev.
    CORS_ALLOW_LOCALHOST: bool = True
    # Google OAuth
    GOOGLE_CLIENT_ID: str
    GOOGLE_CLIENT_SECRET: str
    GOOGLE_REDIRECT_URI: str
    # send email
    email_user: str
    email_pass: str
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    # Chat file uploads — relative paths resolve under the project root (e.g. /app/uploads in Docker).
    # Override with an absolute path when mounting a host volume (e.g. UPLOAD_DIR=/app/uploads).
    UPLOAD_DIR: str = "uploads"
    MAX_IMAGE_SIZE_MB: int = 10
    MAX_DOCUMENT_SIZE_MB: int = 25
    MAX_AUDIO_SIZE_MB: int = 25
    MAX_VIDEO_SIZE_MB: int = 300
    # Images (training media, eBook pictures): the longest side and the total pixels are capped so a small file cannot unpack into a huge bitmap.
    MAX_IMAGE_DIMENSION: int = 8000
    MAX_IMAGE_PIXELS: int = 40_000_000
    # Virus scanning of uploaded images through a ClamAV daemon (clamd). Empty host = not scanned. With CLAMAV_REQUIRED an upload is
    # refused when the scanner cannot be reached; otherwise it is accepted and marked "unscanned".
    CLAMAV_HOST: str = ""
    CLAMAV_PORT: int = 3310
    CLAMAV_REQUIRED: bool = False
    # eBook limits
    EBOOK_MAX_PAGES: int = 500
    EBOOK_MAX_PAGE_HTML_BYTES: int = 200_000
    EBOOK_MAX_IMAGES_PER_PAGE: int = 30
    # Dev-only: used when no JWT is sent (ENVIRONMENT=development)
    DEV_DEFAULT_USER_ID: str = "550e8400-e29b-41d4-a716-446655440000"
    DEV_DEFAULT_USER_ROLE: str = "admin"
    # Allow /auth/dev-token on staging/production test servers
    ENABLE_DEV_TOKEN: bool = False
    # Socket.IO mount path. Production same-host deployments use /api/socket.io.
    # Set SOCKETIO_STANDALONE=true when the API has its own domain and /socket.io is proxied at root.
    SOCKETIO_PATH: str = "/socket.io"
    SOCKETIO_STANDALONE: bool = False
    PUBLIC_API_BASE_URL: str = ""
    # Optional Redis URL — for split deploy / multiple socket server instances (event pub/sub).
    # Does NOT share Engine.IO polling sessions between Gunicorn workers on the same port.
    SOCKETIO_REDIS_URL: str = ""
    # Gunicorn workers for combined socket_app entrypoint. Must stay 1 for polling to work.
    WEB_CONCURRENCY: int = 1
    SOCKET_WORKERS: int = 1
    # Grace period (seconds) before a user with zero active sockets is marked
    # offline — absorbs reconnects/refreshes/transport upgrades without a
    # false user_offline. See app/services/presence_service.py.
    PRESENCE_OFFLINE_GRACE_SECONDS: float = 4.0
    # Speech-to-text (OpenAI Whisper). Set OPENAI_API_KEY to enable transcription.
    OPENAI_API_KEY: str = ""
    SPEECH_TO_TEXT_MODEL: str = "whisper-1"
    # Push notifications — Firebase Cloud Messaging (FCM)
    FIREBASE_CREDENTIALS_PATH: str = ""
    FIREBASE_CREDENTIALS_JSON: str = ""
    # SMS — Bravo provider
    BRAVO_SMS_API_URL: str = ""
    BRAVO_API_KEY: str = ""
    BRAVO_SMS_TIMEOUT_SECONDS: int = 15
    # Keycloak / Invigorate login tokens (RS256)
    KEYCLOAK_ISSUER: str = ""
    KEYCLOAK_AUDIENCE: str = ""
    KEYCLOAK_JWKS_URL: str = ""
    # Name of the HttpOnly cookie set by the Web login flow.  The cookie value
    # is a Keycloak access token and is accepted by REST and Socket.IO in
    # addition to Authorization: Bearer for mobile/API clients.
    WEB_SESSION_COOKIE_NAME: str = "access_token"
    # Comma-separated additional cookie names to check (in order) when
    # WEB_SESSION_COOKIE_NAME is absent — covers a WebAuth provider issuing
    # the session under a different cookie name (e.g. a rename/migration).
    WEB_SESSION_COOKIE_FALLBACK_NAMES: str = "he_session"
    # Invigorate Auth internal API (tenant user lookup for bulk notifications)
    INVIGORATE_AUTH_BASE_URL: str = "https://admin.apis.invigor8.app"
    INVIGORATE_INTERNAL_API_KEY: str = ""
    # Base URL of the Invigorate admin API that serves GET /api/v1/tenant/members.
    # Empty = fall back to INVIGORATE_AUTH_BASE_URL.
    INVIGORATE_ADMIN_API_BASE_URL: str = ""
    # Celery / Redis background jobs
    CELERY_BROKER_URL: str = ""
    CELERY_RESULT_BACKEND: str = ""
    # Training day-before / final-day reminders run on an in-process thread (no Celery worker or
    # beat is deployed). Unset = on in production, off in development; set explicitly to override.
    TRAINING_REMINDERS_ENABLED: bool | None = None
    # Paid training checkout leaves the order unpaid (payment_status pending, enrolment pending_payment) to be paid with POST /payments
    # (purchase_type training_order). Off: the existing behaviour (the order is recorded as confirmed at once, no payment taken).
    TRAINING_CHECKOUT_REQUIRES_PAYMENT: bool = False
    # Paid event checkout (payment_provider not "merchant") leaves the order pending and the registration pending_payment until POST /payments
    # (purchase_type event_order) is verified. Off: the existing behaviour (confirmed at once, no payment taken). See docs/event-paid-checkout.md.
    EVENT_CHECKOUT_REQUIRES_PAYMENT: bool = False
    EVENT_PAYMENT_HOLD_MINUTES: int = 30                    # how long an unpaid event order holds its seat (same as training; to be confirmed)
    # Manual Event registration (Add Attendee / walk-in). Both off as in the revised booking document: paid manual registration is on hold
    # until manual payments are finalised, and a walk-in outside the registration window needs a separately approved rule.
    EVENT_WALK_IN_PAID_ENABLED: bool = False
    EVENT_WALK_IN_AFTER_REGISTRATION_CLOSE: bool = False
    TRAINING_PAYMENT_HOLD_MINUTES: int = 30                 # a paid checkout holds the seat this long for the payment (policy value pending client confirmation)
    TRAINING_REMINDER_INTERVAL_SECONDS: int = 900
    # "Complete your training before the deadline" reminders go to learners who have not finished, this many days before their
    # deadline (the training's end date, or the end of their access if that comes first). Comma separated; empty switches them off.
    TRAINING_DEADLINE_REMINDER_DAYS: str = "7,3,1"
    # Public HTTPS origin used for every file/media link the API returns, e.g. https://chat.wisdomtooth.tech.
    # Mobile blocks cleartext http:// media, and links already stored with a bare-IP http:// host
    # (http://13.207.85.164/api/v1/trainings/upload/...) are rewritten to this origin when served.
    # Falls back to PUBLIC_API_BASE_URL when that one is already an https hostname.
    PUBLIC_MEDIA_BASE_URL: str = ""
    # Rewrite http:// links to https:// in Training API responses and when saving. Unset = on in
    # production, off in development (local servers have no TLS).
    FORCE_HTTPS_MEDIA_URLS: bool | None = None
    # GET /products and /services answer 403 "Catalog access denied" to a logged-in user whose token and
    # /auth/me profile carry no role the catalog recognises, while an anonymous visitor can browse the same
    # list. Off by default (that denial is a deliberate, tested policy). Set true to let such a user browse
    # read-only like an anonymous visitor; writes still need a real role.
    CATALOG_UNRECOGNIZED_ROLE_READ_ONLY: bool = False

    # --- Enterprise self-service setup (POST /enterprises/me/setup). The status a new Enterprise is created with once its tenant owner confirms the
    # business details. 'active' because Auth has already approved the tenant and Events/Trainings refuse draft/pending Enterprises; set 'draft' to
    # keep the Enterprise hidden until someone activates it. The tenant's Auth status must be one of ENTERPRISE_SETUP_TENANT_STATUSES (comma list).
    ENTERPRISE_SELF_SETUP_STATUS: str = "active"
    ENTERPRISE_SETUP_TENANT_STATUSES: str = "active"
    # From this time (ISO, e.g. "2027-01-15T00:00:00Z") a new business needs a setup form chosen by a Super Admin before it can create its
    # Enterprise; businesses created earlier are exempt. Empty = never required (docs/enterprise-forms.md).
    ENTERPRISE_FORM_REQUIRED_FROM: str = ""

    # --- Group chat (docs/group-chat-api.md). Starting values from the product decisions; all are settings so
    # they can change without a release. Items marked "confirm" are waiting on legal / compliance.
    GROUP_MAX_MEMBERS_CARE: int = 15  # confirm
    GROUP_MAX_MEMBERS_PROGRAM: int = 50  # confirm
    # What a chat notification says (docs/chat-notifications.md). 1:1 chats always show the sender and a preview. Program groups (including
    # training and event groups) show the group name, the sender's display name and a preview; a CARE group shows only "New message" with
    # no text unless GROUP_CARE_NOTIFICATION_PREVIEW_ENABLED is turned on: a care team's messages are clinical, and a preview puts them
    # on a lock screen. GROUP_NOTIFICATION_PREVIEW_ENABLED=false brings the earlier "New message" everywhere back for groups.
    # Blog engagement (docs/blog-engagement.md). Comments are judged by the same AI moderation as Event Discussions (the EVENT_DISCUSSION_MODERATION* settings).
    BLOG_COMMENT_MAX_CHARS: int = 500
    BLOG_COMMENT_MAX_DEPTH: int = 3                         # levels of a thread (1 = no replies); a deeper reply joins the deepest allowed level
    BLOG_COMMENT_RATE_LIMIT: int = 10                       # comments, replies and edits one person can send ...
    BLOG_COMMENT_RATE_WINDOW_SECONDS: int = 60              # ... in this many seconds (Event Discussions has no limit of its own to copy)
    BLOG_REPORT_THRESHOLD_SEVERE: int = 1                   # unsafe_medical or harassment: one report is enough to re-check the comment
    BLOG_REPORT_THRESHOLD_OTHER: int = 3                    # offensive, spam or other: this many different people
    # Product media upload (docs/product-media-upload.md)
    PRODUCT_MAX_IMAGE_MB: int = 10
    PRODUCT_MAX_VIDEO_MB: int = 50
    PRODUCT_MEDIA_ORPHAN_DAYS: int = 7                      # an upload no Product refers to is deleted after this
    PROVIDER_APPROVAL_REQUIRES_VERIFICATION: bool = True    # a Super Admin must record the identity / credential checks (POST .../verify) before approving
    PROVIDER_CERTIFICATION_REQUIRED: bool = True            # professions without a licence (coach, trainer) must give a certification and its certificate
    # Applicant documents are uploaded to private, encrypted storage (POST /physicians/documents) and read through short-lived signed links.
    PROVIDER_DOCUMENT_MAX_MB: int = 10
    PROVIDER_VIDEO_MAX_MB: int = 100                        # a video is read into memory to be checked and encrypted: keep this modest
    PROVIDER_DOCUMENT_URL_SECONDS: int = 300
    PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS: bool = False       # true only while a frontend still sends POST /uploads/ URLs (those files are publicly readable)
    # Encryption of ID numbers and documents (app/services/kyc_crypto.py). Production refuses to store them without a key.
    KYC_KEY_PROVIDER: Literal["local", "vault"] = "local"
    KYC_ENCRYPTION_KEY: str = ""
    KYC_HASH_KEY: str = ""                                  # duplicate detection; defaults to KYC_ENCRYPTION_KEY. Never change it once IDs are stored
    # Advisory checks on an application (app/services/provider_verification.py). All off until switched on; none ever blocks a manual review.
    PROVIDER_AI_ENABLED: bool = False                       # master switch: documents / personal data are sent to the AI provider only when this is true
    PROVIDER_AI_API_KEY: str = ""                           # an Anthropic API key; empty = the ANTHROPIC_API_KEY environment variable
    PROVIDER_AI_MODEL: str = "claude-opus-5-5"
    PROVIDER_AI_TIMEOUT_SECONDS: int = 60                   # past this a check is recorded as "unavailable" and review carries on
    PROVIDER_AI_REFUSAL_FALLBACK: bool = True               # let the API retry a declined request on a fallback model (server-side fallbacks)
    PROVIDER_DOCUMENT_AI_ON_SUBMIT: bool = True             # run the document check in the background when an application is submitted
    PROVIDER_ONLINE_CHECK_BLOCKED_DOMAINS: str = "linkedin.com"   # comma separated; the web search never reads these (a LinkedIn profile is not scraped)
    PROVIDER_ONLINE_CHECK_MAX_SEARCHES: int = 5
    PROVIDER_CREDENTIAL_PROVIDER: Literal["none", "manual"] = "none"   # third-party credential verification: none = not connected, manual = a reviewer records the outcome
    PROVIDER_CONSENT_VERSION: str = "2026-12-draft"         # the wording of the applicant consent notice; bump it when legal changes the wording
    PROVIDER_VERIFICATION_SANDBOX_ENABLED: bool = False     # test servers only: a vendor that checks nothing and returns a chosen status
    PROVIDER_VERIFICATION_TIMEOUT_SECONDS: int = 120        # a vendor check still pending after this is recorded as "error"
    PROVIDER_DEEP_LINK_APPLICANT: str = "/provider/application"
    PROVIDER_DEEP_LINK_SUPER_ADMIN: str = "/admin/provider-applications/{application_id}"
    # Enterprise Admin access on approval: an organisation in the identity service with the provider as tenant_owner (app/services/provider_portal_access.py).
    # Off until the identity team confirms what happens for an e-mail that already has an account, and which credentials the call needs.
    PROVIDER_PORTAL_PROVISIONING_ENABLED: bool = False
    PROVIDER_EMAIL_MAX_ATTEMPTS: int = 5                    # a provider notification e-mail that fails is tried this many times in all
    PROVIDER_ADMIN_ALERT_EMAILS: str = ""                   # comma separated; also e-mailed about new applications and expiries (scheduled jobs may not reach the identity directory)
    PROVIDER_PORTAL_MAX_ATTEMPTS: int = 6                   # automatic tries before Super Admins are told
    PROVIDER_IDENTITY_MODULE: str = "enterprise"            # values sent to POST /api/v1/internal/tenants; confirm them with the identity team
    PROVIDER_IDENTITY_INDUSTRY_TYPE: str = "healthcare"
    PROVIDER_IDENTITY_COMPANY_SIZE: str = "1-10"
    PROVIDER_IDENTITY_PLAN: str = "starter"
    # Stripe Connect uses Accounts v2; this version is sent on those requests only, so other Stripe calls are unaffected.
    STRIPE_CONNECT_API_VERSION: str = "2026-12-16.endive"
    # Who carries a connected account's negative balances. It must match the platform's Connect settings in the Stripe Dashboard: Stripe refuses
    # the other value. "stripe" (Stripe Managed Risk, full Dashboard, Stripe collects its fees) or "application" (the platform, Express Dashboard).
    STRIPE_CONNECT_LOSSES_COLLECTOR: Literal["stripe", "application"] = "stripe"
    NOTIFICATION_TOP_CATEGORIES: str = ""                   # comma list: categories shown as a banner at the top of the screen (empty = built-in defaults)
    NOTIFICATION_BOTTOM_CATEGORIES: str = ""                # comma list: categories shown at the bottom of the screen
    FEEDBACK_PROMPT_SNOOZE_HOURS: int = 24                  # a dismissed feedback pop-up is not shown again for this long
    FEEDBACK_PROMPT_MIN_GAP_HOURS: int = 12                 # at most one feedback pop-up per person in this time, whatever the template
    ANALYTICS_ENABLED: bool = True                          # app usage insights (POST /analytics/events); off = events are accepted and dropped
    ANALYTICS_RETENTION_DAYS: int = 180                     # usage events older than this are deleted by the clean-up job
    GAMIFICATION_ENABLED: bool = True                       # off = no points or badges are awarded (what was earned stays)
    GAMIFICATION_LEVEL_POINTS: int = 100                    # points per level
    FEEDBACK_MAX_PER_HOUR: int = 20                         # feedback, suggestions and defect reports one person can send an hour
    # Where products can be bought (docs/product-shipping-and-currency.md)
    GEO_COUNTRY_HEADER: str = ""                            # the CDN header with the visitor's country, e.g. "CF-IPCountry". Empty = only what the app sends
    PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT: bool = False     # true: a product goes on sale only with a bank account in the business's base currency
    # Orders (docs/order-cancellation-and-refunds.md)
    ORDER_REFUND_WINDOW_DAYS: int = 7                       # a customer can ask for a refund this long after delivery
    # Service bookings (docs/service-bookings.md)
    SERVICE_BOOKING_HOLD_MINUTES: int = 15                  # an unpaid booking holds its slot this long (policy value pending client confirmation)
    SERVICE_BOOKING_MERCHANT_REFUND_PERCENT: int = 100     # refund when the clinic cancels a paid booking and sends no refund_percent (policy value pending client confirmation)
    SERVICE_BOOKING_MIN_NOTICE_MINUTES: int = 60            # the earliest a slot can be booked, from now
    SERVICE_BOOKING_MAX_ADVANCE_DAYS: int = 60              # the furthest ahead a slot can be booked
    SERVICE_BOOKING_JOIN_MINUTES_BEFORE: int = 10           # a virtual booking shows its meeting link this long before the start
    SERVICE_BOOKING_CHECK_IN_MINUTES_BEFORE: int = 15       # Start Session (in_progress) opens this long before the start
    SERVICE_BOOKING_RESCHEDULE_PROPOSAL_HOLD_MINUTES: int = 30    # an Enterprise Admin's proposed slot is held this long for the customer
    SERVICE_BOOKING_RESCHEDULE_EMAIL_PROPOSAL_HOLD_MINUTES: int = 1440   # a proposal answered from an e-mail link (manual bookings) is held this long
    SERVICE_BOOKING_RESCHEDULE_REQUEST_HOLD_MINUTES: int = 1440   # a customer's requested slot is held this long for the Enterprise Admin
    SERVICE_BOOKING_RESCHEDULE_MIN_NOTICE_MINUTES: int = 120      # a request / proposal needs this much notice before the original start
    SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED: int = 2              # accepted reschedules per booking
    SERVICE_BOOKING_DEMO_PAYMENT: bool | None = None        # lets a customer mark their own booking paid (no gateway yet): on outside production unless set
    SERVICE_BOOKING_REMINDERS_ENABLED: bool | None = None   # on in production, off elsewhere, unless set
    SERVICE_BOOKING_REMINDER_HOURS: str = "24,1"
    SERVICE_BOOKING_REMINDER_INTERVAL_SECONDS: int = 300
    CHAT_NOTIFICATION_PREVIEW_CHARS: int = 100
    GROUP_NOTIFICATION_PREVIEW_ENABLED: bool = True
    GROUP_CARE_NOTIFICATION_PREVIEW_ENABLED: bool = False
    # Event groups (context_type "event"): owner and pending invitations included. Its own setting, so changing the program
    # limit never changes Events.
    GROUP_MAX_MEMBERS_EVENT: int = 50
    GROUP_MAX_ADMINS: int = 3
    # Training groups: a Provider may create / manage a group for a training only when they are its assigned instructor
    # (Training.instructor_id). Set to false to let every verified Provider of the clinic use every training of the
    # clinic. Enterprise Admins always can, for the trainings of their own clinic.
    GROUP_PROVIDER_REQUIRES_TRAINING_ASSIGNMENT: bool = True
    GROUP_EDIT_WINDOW_MINUTES: int = 15  # confirm
    # Only a provider listed as verified (POST /groups/verified-providers) can create or own a group.
    GROUP_REQUIRE_VERIFIED_PROVIDER: bool = True
    # Whether patients may post to each other in a program group at all (confirm). When false only providers can
    # post there, whatever the admins-only switch says.
    GROUP_PROGRAM_PATIENTS_CAN_POST: bool = True
    # Reactions: never in a care group; in a program group only these.
    GROUP_PROGRAM_REACTIONS: str = "👍,❤️,🙏,👏,😊"
    # Comma-separated words that may not appear in a group name (health conditions). A patient's own name is
    # always refused as well.
    GROUP_NAME_BLOCKED_TERMS: str = ""
    GROUP_EMERGENCY_NUMBER: str = "112"
    # Days the record is kept after a group closes (confirm with legal). Nothing is ever deleted by the API; this is
    # the date shown on the group and used by whatever job later purges.
    GROUP_RETENTION_DAYS: int | None = None
    GROUP_GRIEVANCE_OFFICER_NAME: str = ""
    GROUP_GRIEVANCE_OFFICER_EMAIL: str = ""
    GROUP_GRIEVANCE_OFFICER_PHONE: str = ""
    # Whether someone who WITHDREW CONSENT may still read what they could see before. Off until Compliance approves: today
    # withdrawal ends access at once. The group is listed as "consent withdrawn" either way.
    GROUP_WITHDRAWN_HISTORY_ENABLED: bool = False
    # Screens the notifications open; set them to the app's own routes.
    GROUP_LINK_GROUP: str = "/groups/{group_id}"
    GROUP_LINK_MESSAGE: str = "/groups/{group_id}?message={message_id}"
    GROUP_LINK_REPORT_REVIEW: str = "/groups/reports?report={report_id}"
    GROUP_LINK_MY_REPORT: str = "/groups/my-reports/{report_id}"

    # --- Payments, multi-currency and tax (docs/payments-api.md)
    # Gateway that takes the card / bank payment: test (no money moves; for development and QA), razorpay or stripe.
    PAYMENT_GATEWAY: Literal["test", "razorpay", "stripe", "paypal", "plaid"] = "test"
    PLAID_STRIPE_ACH_ENABLED: bool = False
    PAYPAL_CLIENT_ID: str = ""
    PAYPAL_CLIENT_SECRET: str = ""
    PAYPAL_WEBHOOK_ID: str = ""
    PAYPAL_SANDBOX: bool = True
    PLAID_CLIENT_ID: str = ""
    PLAID_SECRET: str = ""
    PLAID_ENVIRONMENT: Literal["sandbox", "production"] = "sandbox"
    PLAID_COUNTRY_CODES: list[str] = []
    PAYMENT_VAULT_URL: str = ""
    PAYMENT_VAULT_TOKEN: str = ""
    PAYMENT_VAULT_KEY: str = "payments"
    PAYMENT_FIELD_ENCRYPTION: bool | None = None  # None: enabled in production, disabled in development.
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""
    STRIPE_SECRET_KEY: str = ""
    # Wise: the platform's own Business account, for converting its balances (docs/wise-service-fee-commission.md). The token is never returned by any API.
    WISE_API_TOKEN: str = ""
    WISE_PROFILE_ID: str = ""                    # empty: the only business profile of the token
    WISE_MODE: Literal["sandbox", "live"] = "sandbox"
    WISE_API_BASE_URL: str = ""                  # empty: Wise's address for WISE_MODE
    # Stripe Tax: its own key when set, else STRIPE_SECRET_KEY. The provider, mode and fallback are set with PUT /tax/provider-config.
    STRIPE_TAX_SECRET_KEY: str = ""
    TAX_REGISTRATION_EXPIRY_NOTICE_DAYS: int = 30           # Finance is told this many days before a tax registration expires
    STRIPE_WEBHOOK_SECRET: str = ""
    # Signs the test gateway's webhooks; only used while PAYMENT_GATEWAY=test.
    TEST_GATEWAY_WEBHOOK_SECRET: str = "test-webhook-secret"
    # The test gateway moves no money and anyone can complete a payment on it, so it is refused when ENVIRONMENT=production
    # unless this is set (for a staging server that runs in production mode).
    PAYMENT_ALLOW_TEST_GATEWAY: bool = False
    # The currency the books are kept in. Fixed for the organisation: change it only with a finance sign-off.
    PAYMENT_BASE_CURRENCY: str = "INR"
    # Tax needs the customer's country. When the app sends no billing.country and the order has none, the business's location is used, then this
    # (ISO code). Empty = refuse with 422 "billing.country is required".
    PAYMENT_DEFAULT_COUNTRY: str = "IN"
    PAYMENT_GATEWAY_TIMEOUT_SECONDS: int = 20
    # A payment still waiting this long for the gateway is checked against it (and expired when the gateway never saw it).
    PAYMENT_STALE_MINUTES: int = 30
    PAYMENT_MAX_ATTEMPTS: int = 5
    # Risk check: anything at or above REVIEW is held for a person, at or above DENY is refused.
    PAYMENT_RISK_REVIEW_SCORE: int = 50
    PAYMENT_RISK_DENY_SCORE: int = 80
    PAYMENT_RISK_HIGH_AMOUNT_BASE: float = 200000.0
    # Optional outside fraud-scoring service. It is sent the payment's signals and answers {"score": 0-100, "reasons": [...]}.
    # Empty = only the built-in rules. If it does not answer within 3 seconds the built-in rules decide alone.
    FRAUD_SERVICE_URL: str = ""
    STRIPE_PUBLISHABLE_KEY: str = ""
    # Refund target turnaround after approval; a refund still open after this is escalated to the Super Admins.
    REFUND_SLA_HOURS: int = 72
    # A timed quiz that is auto-submitted when the countdown ends reaches the server a little late; this much lateness is accepted.
    ASSESSMENT_SUBMIT_GRACE_SECONDS: int = 60

    # --- Virtual meeting providers (docs/meetings-api.md). Each business connects its own account over OAuth; these identify OUR app
    # to the provider. A provider with no client id is "not configured" and cannot be connected. The Google client here is for
    # Calendar / Meet and must be a different OAuth client from the sign-in one (GOOGLE_CLIENT_ID).
    ZOOM_CLIENT_ID: str = ""
    ZOOM_CLIENT_SECRET: str = ""
    GOOGLE_MEET_CLIENT_ID: str = ""
    GOOGLE_MEET_CLIENT_SECRET: str = ""
    MICROSOFT_CLIENT_ID: str = ""
    MICROSOFT_CLIENT_SECRET: str = ""
    MICROSOFT_TENANT: str = "common"
    # Key that encrypts stored provider tokens (any long random text). Falls back to a key derived from SECRET_KEY, but set its own
    # so that rotating SECRET_KEY does not make every connection unreadable.
    MEETING_TOKEN_ENCRYPTION_KEY: str = ""
    # Public base of THIS API, used to build the OAuth redirect address registered at each provider
    # (<base>/api/v1/meetings/oauth/callback/<provider>). Empty = PUBLIC_API_BASE_URL, then the request's own address.
    MEETING_OAUTH_REDIRECT_BASE: str = ""
    # Minutes before the start from which the Join button is active for a customer.
    MEETING_JOIN_OPENS_MINUTES_BEFORE: int = 15
    MEETING_GENERATION_MAX_ATTEMPTS: int = 5
    MEETING_PROVIDER_TIMEOUT_SECONDS: int = 20
    MEETING_CAPACITY_HOST_SEATS: int = 1                    # places of the meeting account kept for the host when comparing with a listing's capacity
    MEETING_JOBS_ENABLED: bool | None = None
    MEETING_JOBS_INTERVAL_SECONDS: int = 600

    # --- Merchant calendar sync (Google Calendar / Microsoft Outlook, docs/calendar-sync-and-invitations.md). One-way: the platform writes
    # confirmed appointments and scheduled sessions into the business's calendar. Each falls back to the meeting app's client when unset
    # (that client then needs the calendar scopes and the calendar-sync redirect URI added).
    GOOGLE_CALENDAR_CLIENT_ID: str = ""
    GOOGLE_CALENDAR_CLIENT_SECRET: str = ""
    MICROSOFT_CALENDAR_CLIENT_ID: str = ""
    MICROSOFT_CALENDAR_CLIENT_SECRET: str = ""
    MICROSOFT_CALENDAR_TENANT: str = ""
    # Public base of this API for the calendar OAuth redirect (<base>/api/v1/calendar-sync/oauth/callback/<provider>). Empty = MEETING_OAUTH_REDIRECT_BASE.
    CALENDAR_OAUTH_REDIRECT_BASE: str = ""
    CALENDAR_SYNC_MAX_ATTEMPTS: int = 5
    # --- Customer calendar invitations (e-mail with an .ics REQUEST / CANCEL, sent over the SMTP settings above)
    CALENDAR_INVITES_DEFAULT: bool = True                # a business that has not chosen gets invitations sent to its customers
    CALENDAR_INVITE_FROM: str = ""                       # the organiser address in invitations; empty = email_user
    CALENDAR_INVITE_MAX_ATTEMPTS: int = 5

    # --- Event Discussions (docs/event-discussions-api.md)
    # openai = the OpenAI moderation endpoint (needs OPENAI_API_KEY); rules = only the word lists below; off = no AI, so nothing is ever published.
    EVENT_DISCUSSION_MODERATION: str = "openai"
    EVENT_DISCUSSION_MODERATION_TIMEOUT_SECONDS: int = 8
    EVENT_DISCUSSION_FLAG_THRESHOLD: float = 0.4          # any category score at or above this sends the message to review
    EVENT_DISCUSSION_BLOCK_THRESHOLD: float = 0.85        # a severe category at or above this blocks the message
    # Extra words for languages or slang the AI may miss (Tamil, Tanglish), comma separated, matched as whole words, case-insensitive.
    EVENT_DISCUSSION_FLAG_WORDS: str = ""
    EVENT_DISCUSSION_BLOCK_WORDS: str = ""
    EVENT_DISCUSSION_MAX_CHARS: int = 2000
    EVENT_DISCUSSION_JOBS_ENABLED: bool | None = None
    EVENT_DISCUSSION_JOBS_INTERVAL_SECONDS: int = 300
    EVENT_DISCUSSION_UNREAD_NUDGE_HOURS: int = 12          # an unread reply is nudged once after this long
    EVENT_DISCUSSION_PENDING_NUDGE_HOURS: int = 24         # flagged messages waiting this long are nudged, then again after the same wait
    EVENT_DISCUSSION_PENDING_NUDGE_MAX: int = 3
    EVENT_DISCUSSION_QUIET_START_HOUR: int = -1            # UTC hour quiet time starts (0-23); -1 = no quiet hours
    EVENT_DISCUSSION_QUIET_END_HOUR: int = -1
    # Where a notification opens. {event_id} and {message_id} are replaced. The web and mobile teams must confirm the real routes.
    EVENT_DISCUSSION_LINK_PARTICIPANT: str = "/events/{event_id}/discussion?message={message_id}"
    EVENT_DISCUSSION_LINK_ADMIN_MESSAGE: str = "/enterprise/events/{event_id}/discussion?message={message_id}"
    EVENT_DISCUSSION_LINK_ADMIN_FLAGGED: str = "/enterprise/events/{event_id}/discussion/flagged?message={message_id}"
    EVENT_DISCUSSION_LINK_ADMIN_QUEUE: str = "/enterprise/events/{event_id}/discussion/flagged"

    # --- Blogs and news (docs/blogs-api.md)
    BLOG_MAX_IMAGE_MB: int = 5
    BLOG_MAX_DOCUMENT_MB: int = 10
    BLOG_MAX_VIDEO_MB: int = 100                       # a video is read into memory to be checked and scanned: keep this modest
    BLOG_SIGNED_URL_SECONDS: int = 900                 # how long a signed download link works
    BLOG_MAX_ADDITIONAL_IMAGES: int = 10
    BLOG_MAX_REFERENCE_URLS: int = 10
    BLOG_MAX_DOCUMENTS: int = 10
    # Two live or draft posts of one kind in the same business cannot share a title (409 DUPLICATE_TITLE). Switch off to allow repeats.
    BLOG_REQUIRE_UNIQUE_TITLES: bool = True
    # Publishing a form needs it to be reviewed and submitted first (POST /admin/forms/{id}/submit) with no edit since. Off: publish straight from the draft.
    BLOG_FORM_REQUIRE_REVIEW: bool = False
    # The same for Event and Training forms: publishing needs POST .../common/submit with no edit since.
    FORM_REQUIRE_REVIEW: bool = False
    # Where a notification opens the post, for each kind of reader. {post_id} is replaced. Set these to the web app's own routes.
    BLOG_DEEP_LINK_SUPER_ADMIN: str = "/admin/cms/posts/{post_id}"
    BLOG_DEEP_LINK_ENTERPRISE: str = "/enterprise/cms/posts/{post_id}"
    # Platform commission and gateway fee estimate used at settlement (a merchant's own commission overrides it).
    PLATFORM_COMMISSION_PERCENT: float = 10.0
    GATEWAY_FEE_PERCENT: float = 2.0
    GATEWAY_FEE_FIXED_BASE: float = 0.0
    # Where automatic exchange rates come from (Frankfurter / ECB reference rates, no key needed).
    EXCHANGE_RATE_API_URL: str = "https://api.frankfurter.app/latest"
    # Rates older than this are refused for a payment (the customer sees "rates unavailable" instead of a stale price).
    EXCHANGE_RATE_MAX_AGE_HOURS: int = 48
    # The background jobs (refresh rates, check stale payments, refund SLA, due settlements, retry reminders) run on an
    # in-process thread like the training reminders. Unset = on in production, off in development.
    PAYMENT_JOBS_ENABLED: bool | None = None
    # A GSTIN / VAT number with a valid format is approved at once (reverse charge applies) instead of waiting for a Super Admin.
    # Off by default: a format check does not prove the business is registered.
    TAX_ID_AUTO_APPROVE_VALID_FORMAT: bool = False
    PAYMENT_JOBS_INTERVAL_SECONDS: int = 600

    class Config:
        env_file = ".env"

    @property
    def group_program_reactions(self) -> list[str]:
        return [e.strip() for e in self.GROUP_PROGRAM_REACTIONS.split(",") if e.strip()]

    @property
    def group_blocked_name_terms(self) -> list[str]:
        return [t.strip().lower() for t in self.GROUP_NAME_BLOCKED_TERMS.split(",") if t.strip()]

    @property
    def force_https_media_urls(self) -> bool:
        if self.FORCE_HTTPS_MEDIA_URLS is not None:
            return self.FORCE_HTTPS_MEDIA_URLS
        return self.ENVIRONMENT == "production"

    @property
    def training_reminders_enabled(self) -> bool:
        if self.TRAINING_REMINDERS_ENABLED is not None:
            return self.TRAINING_REMINDERS_ENABLED
        return self.ENVIRONMENT == "production"

    @property
    def service_booking_demo_payment(self) -> bool:
        if self.SERVICE_BOOKING_DEMO_PAYMENT is not None:
            return self.SERVICE_BOOKING_DEMO_PAYMENT
        return self.ENVIRONMENT != "production"

    @property
    def service_booking_reminders_enabled(self) -> bool:
        if self.SERVICE_BOOKING_REMINDERS_ENABLED is not None:
            return self.SERVICE_BOOKING_REMINDERS_ENABLED
        return self.ENVIRONMENT == "production"

    @property
    def payment_jobs_enabled(self) -> bool:
        if self.PAYMENT_JOBS_ENABLED is not None:
            return self.PAYMENT_JOBS_ENABLED
        return self.ENVIRONMENT == "production"

    @property
    def celery_broker_url(self) -> str:
        if self.CELERY_BROKER_URL.strip():
            return self.CELERY_BROKER_URL.strip()
        if self.SOCKETIO_REDIS_URL.strip():
            return self.SOCKETIO_REDIS_URL.strip()
        return "redis://localhost:6379/0"

    @property
    def celery_result_backend(self) -> str:
        return self.CELERY_RESULT_BACKEND.strip() or self.celery_broker_url

    @property
    def web_session_cookie_names(self) -> list[str]:
        """Ordered cookie names to check for the WebAuth session token: the
        configured primary name first, then WEB_SESSION_COOKIE_FALLBACK_NAMES
        (comma separated) for a provider issuing the session under a
        different cookie name."""
        names = [self.WEB_SESSION_COOKIE_NAME]
        names += [
            name.strip()
            for name in self.WEB_SESSION_COOKIE_FALLBACK_NAMES.split(",")
            if name.strip() and name.strip() != self.WEB_SESSION_COOKIE_NAME
        ]
        return names

    @property
    def invigorate_admin_api_base_url(self) -> str:
        return (self.INVIGORATE_ADMIN_API_BASE_URL.strip() or self.INVIGORATE_AUTH_BASE_URL.strip()).rstrip("/")

    @property
    def invigorate_internal_api_configured(self) -> bool:
        return bool(
            self.INVIGORATE_AUTH_BASE_URL.strip() and self.INVIGORATE_INTERNAL_API_KEY.strip()
        )

    @property
    def celery_configured(self) -> bool:
        return bool(self.celery_broker_url)

    @property
    def speech_to_text_enabled(self) -> bool:
        return bool(self.OPENAI_API_KEY.strip())

    @property
    def firebase_configured(self) -> bool:
        return bool(
            self.FIREBASE_CREDENTIALS_PATH.strip() or self.FIREBASE_CREDENTIALS_JSON.strip()
        )

    @property
    def bravo_sms_configured(self) -> bool:
        return bool(self.BRAVO_SMS_API_URL.strip() and self.BRAVO_API_KEY.strip())

    @property
    def keycloak_configured(self) -> bool:
        return bool(self.KEYCLOAK_ISSUER.strip())

    @property
    def keycloak_jwks_url(self) -> str:
        if self.KEYCLOAK_JWKS_URL.strip():
            return self.KEYCLOAK_JWKS_URL.strip()
        issuer = self.KEYCLOAK_ISSUER.rstrip("/")
        return f"{issuer}/protocol/openid-connect/certs"

    @staticmethod
    def normalize_socketio_path(path: str) -> str:
        normalized = (path or "/socket.io").strip()
        if not normalized.startswith("/"):
            normalized = f"/{normalized}"
        return normalized.rstrip("/") or "/socket.io"

    @model_validator(mode="after")
    def resolve_socketio_path(self):
        if (
            self.ENVIRONMENT == "production"
            and not self.SOCKETIO_STANDALONE
            and self.normalize_socketio_path(self.SOCKETIO_PATH) == "/socket.io"
        ):
            self.SOCKETIO_PATH = "/api/socket.io"
        else:
            self.SOCKETIO_PATH = self.normalize_socketio_path(self.SOCKETIO_PATH)
        return self

    @model_validator(mode="after")
    def validate_enterprise_form_date(self):
        text = self.ENTERPRISE_FORM_REQUIRED_FROM.strip()
        if text:
            try:
                datetime.fromisoformat(text.replace("Z", "+00:00"))       # a typing mistake must not silently switch the setup gate off
            except ValueError:
                raise ValueError("ENTERPRISE_FORM_REQUIRED_FROM must be an ISO date or time, for example 2027-01-15T00:00:00Z, or empty")
        return self

    @model_validator(mode="after")
    def validate_socketio_worker_config(self):
        if self.SOCKET_WORKERS > 1:
            raise ValueError(
                "SOCKET_WORKERS must be 1 for combined Socket.IO deployment. "
                "Engine.IO polling sessions are stored in memory per worker — Redis does not fix "
                "this on a single Gunicorn port. Use SOCKET_WORKERS=1, or run "
                "split mode: scripts/entrypoint-api.sh (port 8000) + entrypoint-socket.sh (port 8001)."
            )
        return self

    @model_validator(mode="after")
    def validate_production_settings(self):
        if self.ENVIRONMENT != "production":
            return self

        if not self.FRONTEND_URL.strip():
            raise ValueError("FRONTEND_URL is required when ENVIRONMENT=production")

        if not self.CORS_ORIGINS.strip():
            raise ValueError("CORS_ORIGINS is required when ENVIRONMENT=production")

        localhost_markers = ("localhost", "127.0.0.1")
        if any(marker in self.FRONTEND_URL for marker in localhost_markers):
            raise ValueError(
                "FRONTEND_URL must be a production URL when ENVIRONMENT=production"
            )

        return self

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def upload_dir_path(self) -> Path:
        """Absolute path where chat attachments are stored (always writable target for the app)."""
        path = Path(self.UPLOAD_DIR)
        if not path.is_absolute():
            path = _PROJECT_ROOT / path
        return path.resolve()

    @property
    def cors_origins_list(self) -> list[str]:
        if self.CORS_ORIGINS.strip() == "*":
            # With allow_credentials=True, browsers reject "*". Return empty and rely on explicit origins.
            return []

        origins: set[str] = set()
        for origin in self.CORS_ORIGINS.split(","):
            value = origin.strip().rstrip("/")
            if value:
                origins.add(value)

        frontend_url = self.FRONTEND_URL.strip().rstrip("/")
        if frontend_url:
            origins.add(frontend_url)

        if self.CORS_ALLOW_LOCALHOST:
            origins.update(
                {
                    "http://localhost:3000",
                    "http://127.0.0.1:3000",
                    "http://localhost:3001",
                    "http://127.0.0.1:3001",
                    "http://localhost:3002",
                    "http://127.0.0.1:3002",
                }
            )

        return sorted(origins)

    @property
    def cors_origin_regex(self) -> str | None:
        if not self.CORS_ALLOW_LOCALHOST:
            return None
        return r"https?://(localhost|127\.0\.0\.1)(:\d+)?$"


settings = Settings()
