import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.database import Base


# JSON that is plain JSON on SQLite (tests) and JSONB on Postgres.
PORTABLE_JSON = JSON().with_variant(JSONB(), "postgresql")


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    status = Column(String(20), default="open", nullable=False, index=True)
    conversation_type = Column(String(20), default="standard", nullable=False)
    is_read_only = Column(Boolean, default=False, nullable=False)
    subject = Column(String(255), nullable=True)
    context_type = Column(String(50), nullable=True)
    context_id = Column(UUID(as_uuid=True), nullable=True)
    assigned_provider_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    expires_at = Column(DateTime, nullable=True)
    archived_at = Column(DateTime, nullable=True)
    last_message_at = Column(DateTime, nullable=True)
    last_message_preview = Column(String(500), nullable=True)
    created_by = Column(UUID(as_uuid=True), nullable=False, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
    # --- group chat (conversation_type = "group"; see docs/group-chat-api.md). subject is the group name and
    # context_type / context_id link the group to the program, appointment series or care episode it follows.
    group_kind = Column(String(20), nullable=True)  # care | program
    description = Column(String(500), nullable=True)
    avatar_url = Column(String(500), nullable=True)
    admins_only_posting = Column(Boolean, default=False, nullable=False, server_default="false")
    closed_at = Column(DateTime, nullable=True)
    closed_reason = Column(String(255), nullable=True)
    retention_started_at = Column(DateTime, nullable=True)  # the retention period starts when the group closes
    legal_hold = Column(Boolean, default=False, nullable=False, server_default="false")
    legal_hold_reason = Column(String(500), nullable=True)
    # who may read what was posted before they joined: from_join_date | full_history | from_date (with history_visible_from)
    history_visibility = Column(String(20), default="from_join_date", nullable=False, server_default="from_join_date")
    history_visible_from = Column(DateTime, nullable=True)

    participants = relationship(
        "ConversationParticipant",
        back_populates="conversation",
        cascade="all, delete-orphan",
    )
    messages = relationship(
        "Message",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )

    __table_args__ = (
        Index("ix_conversations_status_type", "status", "conversation_type"),
    )


class ConversationParticipant(Base):
    __tablename__ = "conversation_participants"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    role = Column(String(20), default="customer", nullable=False)
    last_read_at = Column(DateTime, nullable=True)
    joined_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    # Archiving is per participant: archiving a chat hides it for the person who archived it only. The
    # customer and the provider each have their own state on the same conversation.
    is_archived = Column(Boolean, default=False, nullable=False, server_default="false")
    archived_at = Column(DateTime, nullable=True)
    # "Delete conversation" is also per participant: it removes the chat from this person's inbox and clears their
    # history (they only ever see messages newer than deleted_at), and leaves the other participant's chat alone.
    # A new message brings the chat back (is_deleted false again) but deleted_at stays as the history cut-off.
    is_deleted = Column(Boolean, default=False, nullable=False, server_default="false")
    deleted_at = Column(DateTime, nullable=True)
    # --- group chat membership. Every 1:1 row is "active"; only an "active" member can read or write.
    membership_status = Column(String(12), default="active", nullable=False, server_default="active", index=True)
    # invited | active | declined | removed | left
    group_role = Column(String(10), nullable=True)  # owner | admin | member
    member_kind = Column(String(10), nullable=True)  # provider | patient (decides who may admin / post / see names)
    display_name = Column(String(120), nullable=True)  # what other patients see in a program group
    is_minor = Column(Boolean, default=False, nullable=False, server_default="false")
    invited_by = Column(UUID(as_uuid=True), nullable=True)
    invited_at = Column(DateTime, nullable=True)
    responded_at = Column(DateTime, nullable=True)
    left_at = Column(DateTime, nullable=True)
    removed_by = Column(UUID(as_uuid=True), nullable=True)
    removed_reason = Column(String(255), nullable=True)
    history_from = Column(DateTime, nullable=True)  # messages from before this are not theirs to see (set on accept)
    history_sharing_consent_at = Column(DateTime, nullable=True)  # a patient agreeing earlier history may be shared
    history_shared_by = Column(UUID(as_uuid=True), nullable=True)
    custom_display_name = Column(String(120), nullable=True)  # the name this member chose for this group
    past_access = Column(PORTABLE_JSON, nullable=True)  # [{"joined", "from", "to", "reason"}] periods still readable after leaving
    former_at = Column(DateTime, nullable=True)  # when the last such period ended; null = nothing to read back
    muted = Column(Boolean, default=False, nullable=False, server_default="false")  # the member's own mute
    muted_until = Column(DateTime, nullable=True)
    pinned = Column(Boolean, default=False, nullable=False, server_default="false")  # pinned in the member's own list
    posting_muted = Column(Boolean, default=False, nullable=False, server_default="false")  # an admin muted them
    posting_muted_until = Column(DateTime, nullable=True)
    posting_muted_by = Column(UUID(as_uuid=True), nullable=True)
    posting_muted_reason = Column(String(255), nullable=True)

    conversation = relationship("Conversation", back_populates="participants")

    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "user_id",
            name="uq_conversation_participants_conversation_user",
        ),
        Index("ix_conversation_participants_user_archived", "user_id", "is_archived"),
        Index("ix_conversation_participants_user_deleted", "user_id", "is_deleted"),
    )


class Message(Base):
    __tablename__ = "messages"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    content = Column(Text, nullable=True)
    message_type = Column(String(20), default="text", nullable=False)
    attachment_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    is_edited = Column(Boolean, default=False, nullable=False)
    edited_at = Column(DateTime, nullable=True)
    # --- group chat. Nothing is ever erased: an edit keeps the original in edit_history, a retract / admin hide only
    # hides the message from the group (hidden_kind) and the original stays in the secure record.
    reply_to_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    mentions = Column(PORTABLE_JSON, nullable=True)  # [user id, ...] tagged with @
    mentions_all = Column(Boolean, default=False, nullable=False, server_default="false")
    edit_history = Column(PORTABLE_JSON, nullable=True)  # [{"content", "edited_at", "edited_by"}, ...] earlier versions
    hidden_kind = Column(String(12), nullable=True)  # retracted (by the author) | admin
    hidden_by = Column(UUID(as_uuid=True), nullable=True)
    hidden_reason = Column(String(255), nullable=True)
    hidden_at = Column(DateTime, nullable=True)
    pinned_at = Column(DateTime, nullable=True)
    pinned_by = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    conversation = relationship("Conversation", back_populates="messages")
    read_receipts = relationship(
        "MessageReadReceipt",
        back_populates="message",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
    )


class MessageReadReceipt(Base):
    __tablename__ = "message_read_receipts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id = Column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    read_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    message = relationship("Message", back_populates="read_receipts")

    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "user_id",
            name="uq_message_read_receipts_message_user",
        ),
    )


class ChatAttachment(Base):
    __tablename__ = "chat_attachments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    message_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    uploaded_by = Column(UUID(as_uuid=True), nullable=False, index=True)
    file_name = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=False)
    mime_type = Column(String(100), nullable=False)
    file_size = Column(Integer, nullable=False)
    attachment_type = Column(String(20), nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)
    transcript = Column(Text, nullable=True)
    transcribed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DeviceToken(Base):
    __tablename__ = "device_tokens"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    token = Column(String(500), nullable=False, unique=True)
    platform = Column(String(20), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, unique=True, index=True)
    push_enabled = Column(Boolean, default=True, nullable=False)
    email_enabled = Column(Boolean, default=True, nullable=False)
    sms_enabled = Column(Boolean, default=False, nullable=False)
    sms_phone_number = Column(String(20), nullable=True)
    in_app_enabled = Column(Boolean, default=True, nullable=False)
    quiet_hours_start = Column(String(5), nullable=True)
    quiet_hours_end = Column(String(5), nullable=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class ChatNotification(Base):
    __tablename__ = "chat_notifications"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    notification_type = Column(String(50), nullable=False)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    data = Column(JSONB, default=dict)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class ChatSubscription(Base):
    __tablename__ = "chat_subscriptions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, unique=True, index=True)
    plan_type = Column(String(20), default="free", nullable=False)
    monthly_message_limit = Column(Integer, default=10, nullable=False)
    messages_used_this_month = Column(Integer, default=0, nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class UserDisplayName(Base):
    """The name a person goes by in chat, learned from their own sign-in (the `name` claim of their token) each time
    they use chat. It lets the other side of a conversation see a real name when the identity service cannot list that
    person (a customer who is not a member of the provider's tenant). Never an e-mail address."""

    __tablename__ = "user_display_names"

    user_id = Column(UUID(as_uuid=True), primary_key=True)
    display_name = Column(String(255), nullable=False)
    source = Column(String(20), nullable=False, default="token")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class UserPresence(Base):
    __tablename__ = "user_presence"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, unique=True, index=True)
    status = Column(String(20), default="offline", nullable=False)
    last_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        # Supports GET /presence/online's WHERE status = 'online' AND updated_at >= cutoff.
        Index("ix_user_presence_status_updated_at", "status", "updated_at"),
    )


class TypingIndicator(Base):
    __tablename__ = "typing_indicators"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    is_typing = Column(Boolean, default=False, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "user_id",
            name="uq_typing_indicators_conversation_user",
        ),
    )


class ProviderAssignment(Base):
    __tablename__ = "provider_assignments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    assigned_by = Column(UUID(as_uuid=True), nullable=False)
    status = Column(String(20), default="active", nullable=False)
    assigned_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    reassigned_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_provider_assignments_conversation_status", "conversation_id", "status"),
    )
