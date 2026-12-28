from fastapi import APIRouter
import logging

logger = logging.getLogger(__name__)
api_router = APIRouter()


def _safe_include(module_path: str, prefix: str = "", tags: list[str] | None = None):
    module = __import__(module_path, fromlist=["router"])
    router = getattr(module, "router")
    api_router.include_router(router, prefix=prefix, tags=tags)


# Configurable Enterprise setup forms: before the Enterprise router so /enterprises/form-assignments is not read as an id
api_router.include_router(__import__("app.api.v1.endpoints.enterprise_forms", fromlist=["router"]).router, prefix="/enterprises")

# Enterprise Management
_safe_include("app.api.v1.endpoints.enterprise", prefix="/enterprises", tags=["Enterprise"])
_safe_include(
    "app.api.v1.endpoints.enterprise_locations",
    prefix="/enterprises",
    tags=["Enterprise Locations"],
)

# Enterprise Locations (direct access)
_safe_include("app.api.v1.endpoints.location", prefix="/locations", tags=["Enterprise Locations"])

# Products
_safe_include("app.api.v1.endpoints.product", prefix="/products", tags=["Products"])

# Services
_safe_include("app.api.v1.endpoints.service", prefix="/services", tags=["Services"])

# Service bookings: slots and booking settings under /services, the bookings themselves, my bookings, an enterprise's bookings
_service_booking = __import__("app.api.v1.endpoints.service_booking", fromlist=["router"])
api_router.include_router(_service_booking.service_router, prefix="/services", tags=["Service Bookings"])
api_router.include_router(_service_booking.router, prefix="/service-bookings", tags=["Service Bookings"])
api_router.include_router(_service_booking.me_router, prefix="/users/me/service-bookings", tags=["Service Bookings"])
api_router.include_router(_service_booking.enterprise_router, prefix="/enterprises", tags=["Service Bookings"])

# Dynamic attributes
_safe_include(
    "app.api.v1.endpoints.attribute",
    prefix="/dynamic-attributes",
    tags=["Dynamic Attributes"],
)
# Backward-compatible alias
_safe_include(
    "app.api.v1.endpoints.attribute",
    prefix="/attributes",
    tags=["Dynamic Attributes (Legacy)"],
)

# Events
# Before the Events router: /events/media/... must not be read as /events/{event_id}/...
_safe_include("app.api.v1.endpoints.event_media", prefix="/events/media", tags=["Event Media"])
# Event and Training forms in the common form contract (read only; full paths): before the Events and Trainings routers
_form_common = __import__("app.api.v1.endpoints.form_common", fromlist=["router"])
api_router.include_router(_form_common.router)

# Event Discussions: before the Events router so /events/{event_id}/discussion/... is read as a discussion path
_discussion = __import__("app.api.v1.endpoints.event_discussion", fromlist=["router"])
api_router.include_router(_discussion.router, prefix="/events/{event_id}/discussion", tags=["Event Discussions"])
api_router.include_router(_discussion.overview_router, prefix="/event-discussions", tags=["Event Discussions"])
_safe_include("app.api.v1.endpoints.event", prefix="/events", tags=["Events"])
_safe_include("app.api.v1.endpoints.event_category", prefix="/event-categories", tags=["Event Categories"])
_safe_include("app.api.v1.endpoints.event_type", prefix="/event-types", tags=["Event Types"])
_safe_include("app.api.v1.endpoints.training", prefix="/trainings", tags=["Trainings"])
_safe_include("app.api.v1.endpoints.training_category", prefix="/training-categories", tags=["Training Categories"])
# Courses — alias of Trainings. Same model, same table, same data; "Course" is
# just the frontend/product name for a Training. No separate entity.
_safe_include("app.api.v1.endpoints.training", prefix="/courses", tags=["Courses"])
_safe_include("app.api.v1.endpoints.program", prefix="/programs", tags=["Programs"])

# eBook lessons (structured pages, draft / published, approval, reading progress) and the image assets they use
_safe_include("app.api.v1.endpoints.ebook", prefix="/trainings", tags=["eBooks"])
_safe_include("app.api.v1.endpoints.ebook", prefix="/courses", tags=["eBooks"])
api_router.include_router(__import__("app.api.v1.endpoints.ebook", fromlist=["admin_router"]).admin_router, prefix="/admin", tags=["eBooks (Super Admin review)"])
_safe_include("app.api.v1.endpoints.media", prefix="/media", tags=["Media"])

# CMS — Blogs
_safe_include("app.api.v1.endpoints.blog", prefix="/cms/blogs", tags=["CMS — Blogs"])
# Blog engagement: likes, saves, comments, reports and their moderation (same prefix; registered after the blog router)
_safe_include("app.api.v1.endpoints.blog_engagement", prefix="/cms/blogs", tags=["CMS — Blog engagement"])

# Virtual meeting providers (Zoom, Google Meet, Microsoft Teams)
_safe_include("app.api.v1.endpoints.meeting", prefix="/meetings", tags=["Virtual Meetings"])
# Unified calendar: Service appointments, Event sessions and Training live sessions
_safe_include("app.api.v1.endpoints.unified_calendar", prefix="/calendar", tags=["Calendar"])
# Merchant calendar sync (Google / Outlook) and customer calendar invitations
_safe_include("app.api.v1.endpoints.calendar_sync", prefix="/calendar-sync", tags=["Calendar Sync"])
# Platform readiness of the calendar and meeting integrations (Super Admin)
_safe_include("app.api.v1.endpoints.integrations", prefix="/integrations", tags=["Integrations"])

# Individual physicians: onboarding, country registration rules, review, free consultations
_safe_include("app.api.v1.endpoints.physician", prefix="/physicians", tags=["Physician Onboarding"])

# Payments, multi-currency, tax, invoices, refunds and merchant settlement
from app.api.v1.endpoints.payment_module import router as payment_module_router
api_router.include_router(payment_module_router, prefix="/billing")
_safe_include("app.api.v1.endpoints.currency", prefix="/currencies", tags=["Currency"])
_safe_include("app.api.v1.endpoints.commerce", prefix="/commerce", tags=["Commerce"])
_safe_include("app.api.v1.endpoints.tax", prefix="/tax", tags=["Tax"])
_safe_include("app.api.v1.endpoints.payment", prefix="/payments", tags=["Payments"])
_safe_include("app.api.v1.endpoints.coupon", prefix="/coupons", tags=["Coupons"])
_safe_include("app.api.v1.endpoints.payment_method", prefix="/payment-methods", tags=["Payments"])
_safe_include("app.api.v1.endpoints.invoice", prefix="/invoices", tags=["Invoices"])
_safe_include("app.api.v1.endpoints.refund", prefix="/refunds", tags=["Refunds"])
_safe_include("app.api.v1.endpoints.settlement", prefix="/settlements", tags=["Settlement"])
_safe_include("app.api.v1.endpoints.payment_report", prefix="/payment-reports", tags=["Payment Reports"])
_safe_include("app.api.v1.endpoints.finance", prefix="/finance", tags=["Finance"])
_safe_include("app.api.v1.endpoints.pricing_policy", prefix="/finance", tags=["Service fee and commission"])
_safe_include("app.api.v1.endpoints.wise", prefix="/finance", tags=["Wise"])

# Feedback, suggestions and defect reports; the provider's own dashboard
_safe_include("app.api.v1.endpoints.feedback_prompts", prefix="/feedback", tags=["Customer feedback loop"])      # before /feedback/{id}
_safe_include("app.api.v1.endpoints.feedback", prefix="/feedback", tags=["Feedback and defect reports"])
_safe_include("app.api.v1.endpoints.usage_analytics", prefix="/analytics", tags=["Usage analytics"])
_safe_include("app.api.v1.endpoints.gamification", prefix="/gamification", tags=["Gamification"])
_safe_include("app.api.v1.endpoints.provider_dashboard", prefix="/providers", tags=["Provider dashboard"])

# Search APIs
_safe_include("app.api.v1.endpoints.search", prefix="/search", tags=["Search"])
_safe_include("app.api.v1.endpoints.review_admin", prefix="/reviews", tags=["Reviews"])

# Onboarding form templates
_safe_include(
    "app.api.v1.endpoints.onboarding_form",
    prefix="/onboarding-forms",
    tags=["Onboarding Forms"],
)

# Chat system
_safe_include("app.api.v1.endpoints.conversation", prefix="/conversations", tags=["Conversations"])
_safe_include("app.api.v1.endpoints.group_chat", prefix="/groups", tags=["Group Chat"])
_safe_include(
    "app.api.v1.endpoints.conversation_messages",
    prefix="/conversations",
    tags=["Conversations"],
)
_safe_include(
    "app.api.v1.endpoints.typing_indicator",
    prefix="/conversations",
    tags=["Typing Indicator"],
)
_safe_include("app.api.v1.endpoints.message", prefix="/messages", tags=["Messages"])
_safe_include("app.api.v1.endpoints.attachment", prefix="/attachments", tags=["Attachments"])
_safe_include("app.api.v1.endpoints.uploads", prefix="/uploads", tags=["Uploads"])
_safe_include(
    "app.api.v1.endpoints.chat_notification",
    prefix="/notifications",
    tags=["Chat Notifications"],
)
_safe_include(
    "app.api.v1.endpoints.platform_notification",
    prefix="/notifications",
    tags=["Platform Notifications"],
)
_safe_include("app.api.v1.endpoints.user_notification", prefix="/users", tags=["User Notifications"])
_safe_include(
    "app.api.v1.endpoints.notification_template",
    prefix="/notification-templates",
    tags=["Notification Templates"],
)
_safe_include("app.api.v1.endpoints.device", prefix="/devices", tags=["Devices"])
_safe_include(
    "app.api.v1.endpoints.provider_assignment",
    prefix="/providers",
    tags=["Provider Assignment"],
)
_safe_include(
    "app.api.v1.endpoints.chat_subscription",
    prefix="/subscriptions",
    tags=["Chat Subscriptions"],
)
_safe_include("app.api.v1.endpoints.presence", prefix="/presence", tags=["Presence"])
_safe_include("app.api.v1.endpoints.socket_io", prefix="/socket-io", tags=["Socket.IO"])
_safe_include("app.api.v1.endpoints.chat_admin", prefix="/admin/chat", tags=["Chat Administration"])
_safe_include("app.api.v1.endpoints.admin", prefix="/admin", tags=["Admin — Approvals"])
# Event form builder — mounted twice for WebAuth/cookie compatibility with Events routes
_safe_include(
    "app.api.v1.endpoints.event_form_config_admin",
    prefix="/events/form-configuration/admin",
    tags=["Event Form Configuration (Super Admin)"],
)
_safe_include(
    "app.api.v1.endpoints.event_form_config_admin",
    prefix="/admin/event-form-configurations",
    tags=["Event Form Configuration (Super Admin)"],
)
# Training form builder — preferred + legacy admin paths (mirror Events)
_safe_include(
    "app.api.v1.endpoints.training_form_config_admin",
    prefix="/trainings/form-configuration/admin",
    tags=["Training Form Configuration (Super Admin)"],
)
_safe_include(
    "app.api.v1.endpoints.training_form_config_admin",
    prefix="/admin/training-form-configurations",
    tags=["Training Form Configuration (Super Admin)"],
)
# Program form builder — preferred + legacy admin paths (mirror Training/Events)
_safe_include(
    "app.api.v1.endpoints.program_form_config_admin",
    prefix="/programs/form-configuration/admin",
    tags=["Program Form Configuration (Super Admin)"],
)
_safe_include(
    "app.api.v1.endpoints.program_form_config_admin",
    prefix="/admin/program-form-configurations",
    tags=["Program Form Configuration (Super Admin)"],
)

# Cart + Orders (full cart: add multiple → view → checkout together)
_safe_include("app.api.v1.endpoints.cart", prefix="/cart", tags=["Cart"])

# Saved addresses (per-user address book, e.g. for checkout)
_safe_include("app.api.v1.endpoints.address", prefix="/addresses", tags=["Addresses"])

# Authentication + system
_safe_include("app.api.v1.endpoints.auth", prefix="/auth", tags=["Authentication"])
_safe_include("app.api.v1.endpoints.system", prefix="", tags=["System"])
_safe_include("app.api.v1.endpoints.my_trainings", prefix="/me", tags=["Trainings"])
