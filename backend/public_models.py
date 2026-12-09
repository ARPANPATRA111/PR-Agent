"""Additive public-v2 persistence model.

Legacy ORM tables remain in ``memory.py`` until the beta migration has been
verified. Production schema changes for these models are owned by Alembic.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import declarative_base, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

PublicBase = declarative_base(metadata=MetaData(naming_convention=NAMING_CONVENTION))


def utc_timestamp():
    return func.now()


class TimestampMixin:
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
        onupdate=utc_timestamp(),
    )
    version = Column(
        Integer,
        nullable=False,
        server_default="1",
    )


class PublicUser(PublicBase):
    """Public identity row, backfilled additively from legacy users."""

    __tablename__ = "app_users"

    id = Column(Integer, primary_key=True)
    telegram_id = Column(BigInteger, nullable=False, unique=True, index=True)
    username = Column(String(255), nullable=True)
    first_name = Column(String(255), nullable=False)
    last_name = Column(String(255), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    last_active = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    streak = Column(Integer, nullable=False, server_default="0")
    total_entries = Column(Integer, nullable=False, server_default="0")
    preferences = Column(JSON, nullable=False, server_default="{}")


class OwnerRecordCounter(PublicBase):
    """Atomic, owner-scoped counters for identifiers shown outside the backend."""

    __tablename__ = "owner_record_counters"

    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    record_type = Column(String(32), primary_key=True)
    last_value = Column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint("last_value >= 0", name="last_value_nonnegative"),
        CheckConstraint(
            "record_type IN ('work_log', 'note', 'ledger_entry', 'nutrition_log')",
            name="record_type_supported",
        ),
    )


class UserPreference(PublicBase, TimestampMixin):
    __tablename__ = "user_preferences"

    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    timezone = Column(String(64), nullable=False, server_default="UTC")
    locale = Column(String(16), nullable=True)
    sunday_digest_enabled = Column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    calorie_target = Column(Numeric(12, 2), nullable=True)
    protein_target_grams = Column(Numeric(12, 3), nullable=True)
    carbohydrate_target_grams = Column(Numeric(12, 3), nullable=True)
    fat_target_grams = Column(Numeric(12, 3), nullable=True)
    default_milk_serving_ml = Column(
        Numeric(10, 2),
        nullable=False,
        server_default="250",
    )
    measurement_system = Column(
        String(16),
        nullable=False,
        server_default="metric",
    )
    nutrition_confirmation_required = Column(
        Boolean,
        nullable=False,
        server_default="true",
    )

    __table_args__ = (
        CheckConstraint(
            "calorie_target IS NULL OR calorie_target >= 0",
            name="calorie_target_nonnegative",
        ),
        CheckConstraint(
            "protein_target_grams IS NULL OR protein_target_grams >= 0",
            name="protein_target_nonnegative",
        ),
        CheckConstraint(
            "carbohydrate_target_grams IS NULL OR carbohydrate_target_grams >= 0",
            name="carbohydrate_target_nonnegative",
        ),
        CheckConstraint(
            "fat_target_grams IS NULL OR fat_target_grams >= 0",
            name="fat_target_nonnegative",
        ),
        CheckConstraint(
            "default_milk_serving_ml > 0 AND default_milk_serving_ml <= 5000",
            name="milk_serving_supported",
        ),
        CheckConstraint(
            "measurement_system IN ('metric', 'imperial')",
            name="measurement_system_supported",
        ),
    )


class PrivateFact(PublicBase, TimestampMixin):
    """Encrypted user fact; plaintext values never enter ordinary columns."""

    __tablename__ = "private_facts"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    record_uuid = Column(String(36), nullable=False, unique=True)
    fact_type = Column(String(32), nullable=False)
    label = Column(String(160), nullable=False)
    masked_value = Column(String(64), nullable=False)
    ciphertext = Column(LargeBinary, nullable=False)
    nonce = Column(LargeBinary, nullable=False)
    key_id = Column(String(32), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "fact_type IN ('aadhaar_last4', 'phone', 'bank_account', 'ifsc', "
            "'academic_score', 'other_permitted')",
            name="fact_type_supported",
        ),
        Index("ix_private_facts_owner_id_fact_type", "owner_id", "fact_type"),
        Index("ix_private_facts_owner_id_created_at", "owner_id", "created_at"),
    )


class PrivateFactAudit(PublicBase):
    """Content-free owner-scoped access trail for encrypted facts."""

    __tablename__ = "private_fact_audits"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    record_uuid = Column(String(36), nullable=False)
    action = Column(String(16), nullable=False)
    channel = Column(String(24), nullable=False, server_default="mini_app")
    occurred_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('create', 'update', 'reveal', 'delete')",
            name="action_supported",
        ),
        CheckConstraint(
            "channel IN ('mini_app', 'telegram')",
            name="channel_supported",
        ),
        Index(
            "ix_private_fact_audits_owner_id_occurred_at_utc",
            "owner_id",
            "occurred_at_utc",
        ),
    )


class WorkLog(PublicBase, TimestampMixin):
    __tablename__ = "work_logs"

    id = Column(Integer, primary_key=True)
    public_id = Column(Integer, nullable=False)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    original_text = Column(Text, nullable=False)
    cleaned_text = Column(Text, nullable=True)
    category = Column(String(64), nullable=True)
    tags = Column(JSON, nullable=False, default=list, server_default="[]")
    logged_at_utc = Column(DateTime(timezone=True), nullable=False)
    user_local_date = Column(Date, nullable=False)
    timezone = Column(String(64), nullable=False)
    capture_source = Column(String(32), nullable=False)
    voice_file_id = Column(String(255), nullable=True)
    legacy_raw_entry_id = Column(Integer, nullable=True, unique=True)
    idempotency_key = Column(String(128), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_work_logs_owner_id_idempotency_key",
        ),
        UniqueConstraint(
            "owner_id",
            "public_id",
            name="uq_work_logs_owner_id_public_id",
        ),
        Index(
            "ix_work_logs_owner_id_logged_at_utc",
            "owner_id",
            "logged_at_utc",
        ),
        Index(
            "ix_work_logs_owner_id_user_local_date",
            "owner_id",
            "user_local_date",
        ),
        Index(
            "ix_work_logs_owner_id_category",
            "owner_id",
            "category",
        ),
    )


class Note(PublicBase, TimestampMixin):
    __tablename__ = "notes"

    id = Column(Integer, primary_key=True)
    public_id = Column(Integer, nullable=False)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    tags = Column(JSON, nullable=False, default=list, server_default="[]")
    pinned = Column(Boolean, nullable=False, server_default="false")
    capture_source = Column(String(32), nullable=False)
    idempotency_key = Column(String(128), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_notes_owner_id_idempotency_key",
        ),
        UniqueConstraint(
            "owner_id",
            "public_id",
            name="uq_notes_owner_id_public_id",
        ),
        Index("ix_notes_owner_id_pinned", "owner_id", "pinned"),
        Index("ix_notes_owner_id_updated_at", "owner_id", "updated_at"),
    )


class Reminder(PublicBase, TimestampMixin):
    __tablename__ = "reminders"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    timezone = Column(String(64), nullable=False)
    schedule_type = Column(String(16), nullable=False)
    scheduled_local_time = Column(String(8), nullable=True)
    next_run_at_utc = Column(DateTime(timezone=True), nullable=True)
    recurrence_rule = Column(JSON, nullable=True)
    enabled = Column(Boolean, nullable=False, server_default="true")
    last_run_at_utc = Column(DateTime(timezone=True), nullable=True)
    last_success_at_utc = Column(DateTime(timezone=True), nullable=True)
    retry_count = Column(Integer, nullable=False, server_default="0")
    last_error_category = Column(String(64), nullable=True)
    idempotency_key = Column(String(128), nullable=True)

    deliveries = relationship(
        "ReminderDelivery",
        back_populates="reminder",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint(
            "schedule_type IN ('once', 'daily', 'weekly')",
            name="schedule_type_supported",
        ),
        CheckConstraint("retry_count >= 0", name="retry_count_nonnegative"),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_reminders_owner_id_idempotency_key",
        ),
        Index(
            "ix_reminders_owner_id_enabled_next_run_at_utc",
            "owner_id",
            "enabled",
            "next_run_at_utc",
        ),
        Index(
            "ix_reminders_enabled_next_run_at_utc",
            "enabled",
            "next_run_at_utc",
        ),
    )


class ReminderDelivery(PublicBase, TimestampMixin):
    __tablename__ = "reminder_deliveries"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    reminder_id = Column(
        Integer,
        ForeignKey("reminders.id", ondelete="CASCADE"),
        nullable=False,
    )
    scheduled_occurrence_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
    )
    idempotency_key = Column(String(160), nullable=False, unique=True)
    status = Column(String(24), nullable=False, server_default="pending")
    attempt_count = Column(Integer, nullable=False, server_default="0")
    delivered_at_utc = Column(DateTime(timezone=True), nullable=True)
    last_error_category = Column(String(64), nullable=True)
    next_attempt_at_utc = Column(DateTime(timezone=True), nullable=True)
    claimed_at_utc = Column(DateTime(timezone=True), nullable=True)
    lease_expires_at_utc = Column(DateTime(timezone=True), nullable=True)
    telegram_message_id = Column(BigInteger, nullable=True)

    reminder = relationship("Reminder", back_populates="deliveries")

    __table_args__ = (
        UniqueConstraint(
            "reminder_id",
            "scheduled_occurrence_at_utc",
            name="uq_reminder_delivery_occurrence",
        ),
        CheckConstraint(
            "status IN "
            "('pending', 'claimed', 'sent', 'failed', 'dead_letter', 'cancelled')",
            name="status_supported",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="attempt_count_nonnegative",
        ),
        Index(
            "ix_reminder_deliveries_owner_id_status",
            "owner_id",
            "status",
        ),
        Index(
            "ix_reminder_deliveries_status_next_attempt_at_utc",
            "status",
            "next_attempt_at_utc",
        ),
    )


class LedgerEntry(PublicBase, TimestampMixin):
    __tablename__ = "ledger_entries"

    id = Column(Integer, primary_key=True)
    public_id = Column(Integer, nullable=False)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    direction = Column(String(8), nullable=False)
    amount_minor = Column(BigInteger, nullable=False)
    currency = Column(String(3), nullable=False)
    category = Column(String(64), nullable=True)
    description = Column(Text, nullable=False)
    transaction_at_utc = Column(DateTime(timezone=True), nullable=False)
    user_local_date = Column(Date, nullable=False)
    timezone = Column(String(64), nullable=False)
    capture_source = Column(String(32), nullable=False)
    idempotency_key = Column(String(128), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "direction IN ('expense', 'income')",
            name="direction_supported",
        ),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        CheckConstraint(
            "currency = UPPER(currency) AND length(currency) = 3",
            name="currency_iso_format",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_ledger_entries_owner_id_idempotency_key",
        ),
        UniqueConstraint(
            "owner_id",
            "public_id",
            name="uq_ledger_entries_owner_id_public_id",
        ),
        Index(
            "ix_ledger_entries_owner_id_transaction_at_utc",
            "owner_id",
            "transaction_at_utc",
        ),
        Index(
            "ix_ledger_entries_owner_id_user_local_date_currency",
            "owner_id",
            "user_local_date",
            "currency",
        ),
        Index(
            "ix_ledger_entries_owner_id_category",
            "owner_id",
            "category",
        ),
    )


class NutritionLog(PublicBase, TimestampMixin):
    __tablename__ = "nutrition_logs"

    id = Column(Integer, primary_key=True)
    public_id = Column(Integer, nullable=False)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    meal_name = Column(String(128), nullable=True)
    logged_at_utc = Column(DateTime(timezone=True), nullable=False)
    user_local_date = Column(Date, nullable=False)
    timezone = Column(String(64), nullable=False)
    original_text = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, server_default="draft")
    visible_assumptions = Column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    provider_metadata = Column(
        JSON,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    clarification_question = Column(Text, nullable=True)
    total_calories = Column(Numeric(12, 2), nullable=False, server_default="0")
    total_protein_grams = Column(
        Numeric(12, 3),
        nullable=False,
        server_default="0",
    )
    total_carbohydrate_grams = Column(Numeric(12, 3), nullable=True)
    total_fat_grams = Column(Numeric(12, 3), nullable=True)
    estimation_source = Column(String(64), nullable=False)
    overall_confidence = Column(Numeric(5, 4), nullable=True)
    confirmed_by_user = Column(Boolean, nullable=False, server_default="false")
    user_modified = Column(Boolean, nullable=False, server_default="false")
    idempotency_key = Column(String(128), nullable=True)

    items = relationship(
        "NutritionItem",
        back_populates="nutrition_log",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint("total_calories >= 0", name="calories_nonnegative"),
        CheckConstraint(
            "status IN ('draft', 'confirmed', 'unestimated')",
            name="status_supported",
        ),
        CheckConstraint(
            "total_protein_grams >= 0",
            name="protein_nonnegative",
        ),
        CheckConstraint(
            "total_carbohydrate_grams IS NULL OR total_carbohydrate_grams >= 0",
            name="carbohydrate_nonnegative",
        ),
        CheckConstraint(
            "total_fat_grams IS NULL OR total_fat_grams >= 0",
            name="fat_nonnegative",
        ),
        CheckConstraint(
            "overall_confidence IS NULL OR "
            "(overall_confidence >= 0 AND overall_confidence <= 1)",
            name="confidence_range",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_nutrition_logs_owner_id_idempotency_key",
        ),
        UniqueConstraint(
            "owner_id",
            "public_id",
            name="uq_nutrition_logs_owner_id_public_id",
        ),
        Index(
            "ix_nutrition_logs_owner_id_logged_at_utc",
            "owner_id",
            "logged_at_utc",
        ),
        Index(
            "ix_nutrition_logs_owner_id_user_local_date",
            "owner_id",
            "user_local_date",
        ),
    )


class NutritionItem(PublicBase, TimestampMixin):
    __tablename__ = "nutrition_items"

    id = Column(Integer, primary_key=True)
    nutrition_log_id = Column(
        Integer,
        ForeignKey("nutrition_logs.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    original_item_text = Column(Text, nullable=False)
    normalized_name = Column(String(255), nullable=False)
    quantity_value = Column(Numeric(12, 3), nullable=True)
    quantity_unit = Column(String(32), nullable=True)
    portion_description = Column(String(255), nullable=True)
    visible_assumptions = Column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    estimated_grams = Column(Numeric(12, 3), nullable=True)
    calories = Column(Numeric(12, 2), nullable=False)
    protein_grams = Column(Numeric(12, 3), nullable=False)
    carbohydrate_grams = Column(Numeric(12, 3), nullable=True)
    fat_grams = Column(Numeric(12, 3), nullable=True)
    estimation_source = Column(String(64), nullable=False)
    confidence = Column(Numeric(5, 4), nullable=True)
    user_modified = Column(Boolean, nullable=False, server_default="false")

    nutrition_log = relationship("NutritionLog", back_populates="items")

    __table_args__ = (
        CheckConstraint(
            "quantity_value IS NULL OR quantity_value > 0",
            name="quantity_positive",
        ),
        CheckConstraint(
            "estimated_grams IS NULL OR estimated_grams >= 0",
            name="estimated_grams_nonnegative",
        ),
        CheckConstraint("calories >= 0", name="calories_nonnegative"),
        CheckConstraint("protein_grams >= 0", name="protein_nonnegative"),
        CheckConstraint(
            "carbohydrate_grams IS NULL OR carbohydrate_grams >= 0",
            name="carbohydrate_nonnegative",
        ),
        CheckConstraint(
            "fat_grams IS NULL OR fat_grams >= 0",
            name="fat_nonnegative",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="confidence_range",
        ),
        Index(
            "ix_nutrition_items_owner_id_nutrition_log_id",
            "owner_id",
            "nutrition_log_id",
        ),
    )


class TrackedGoal(PublicBase, TimestampMixin):
    # The legacy ``goals`` table is intentionally retained unchanged.
    __tablename__ = "tracked_goals"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    target_value = Column(Numeric(18, 4), nullable=True)
    current_value = Column(Numeric(18, 4), nullable=False, server_default="0")
    unit = Column(String(32), nullable=True)
    start_date = Column(Date, nullable=False)
    due_date = Column(Date, nullable=True)
    status = Column(String(16), nullable=False, server_default="active")
    idempotency_key = Column(String(128), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name="status_supported",
        ),
        CheckConstraint(
            "target_value IS NULL OR target_value >= 0",
            name="target_nonnegative",
        ),
        CheckConstraint(
            "current_value >= 0",
            name="current_nonnegative",
        ),
        CheckConstraint(
            "due_date IS NULL OR due_date >= start_date",
            name="due_date_after_start",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_tracked_goals_owner_id_idempotency_key",
        ),
        Index("ix_tracked_goals_owner_id_status", "owner_id", "status"),
        Index("ix_tracked_goals_owner_id_due_date", "owner_id", "due_date"),
    )


class Budget(PublicBase, TimestampMixin):
    """A monthly spending limit for one expense category in one currency."""

    __tablename__ = "budgets"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    category = Column(String(64), nullable=False)
    currency = Column(String(3), nullable=False)
    monthly_limit_minor = Column(BigInteger, nullable=False)

    __table_args__ = (
        CheckConstraint("monthly_limit_minor > 0", name="limit_positive"),
        CheckConstraint("length(currency) = 3", name="currency_code_length"),
        UniqueConstraint(
            "owner_id",
            "category",
            "currency",
            name="uq_budgets_owner_id_category_currency",
        ),
    )


class UserFeedback(PublicBase):
    """Free-text product feedback sent with /feedback."""

    __tablename__ = "user_feedback"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    message = Column(Text, nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )

    __table_args__ = (
        CheckConstraint("length(message) <= 2000", name="message_length"),
        Index("ix_user_feedback_created_at", "created_at"),
    )


class TelegramMessage(PublicBase, TimestampMixin):
    __tablename__ = "telegram_messages"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    telegram_chat_id = Column(BigInteger, nullable=False)
    telegram_message_id = Column(BigInteger, nullable=False)
    direction = Column(String(8), nullable=False)
    purpose = Column(String(32), nullable=False)
    processed_at_utc = Column(DateTime(timezone=True), nullable=True)
    delete_after_utc = Column(DateTime(timezone=True), nullable=True)
    deleted_at_utc = Column(DateTime(timezone=True), nullable=True)
    cleanup_status = Column(
        String(24),
        nullable=False,
        server_default="pending",
    )
    cleanup_attempt_count = Column(Integer, nullable=False, server_default="0")
    next_cleanup_attempt_at_utc = Column(DateTime(timezone=True), nullable=True)
    cleanup_claimed_at_utc = Column(DateTime(timezone=True), nullable=True)
    cleanup_lease_expires_at_utc = Column(
        DateTime(timezone=True),
        nullable=True,
    )
    cleanup_error_category = Column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "telegram_chat_id",
            "telegram_message_id",
            name="uq_telegram_messages_chat_message",
        ),
        CheckConstraint(
            "direction IN ('inbound', 'outbound')",
            name="direction_supported",
        ),
        CheckConstraint(
            "cleanup_status IN "
            "('pending', 'claimed', 'deleted', 'failed', 'dead_letter', 'cancelled')",
            name="cleanup_status_supported",
        ),
        CheckConstraint(
            "cleanup_attempt_count >= 0",
            name="cleanup_attempt_count_nonnegative",
        ),
        Index(
            "ix_telegram_messages_owner_id_delete_after_utc",
            "owner_id",
            "delete_after_utc",
        ),
        Index(
            "ix_telegram_messages_cleanup_status_next_attempt",
            "cleanup_status",
            "next_cleanup_attempt_at_utc",
        ),
    )


class ApplicationSession(PublicBase):
    __tablename__ = "sessions"

    id = Column(String(64), primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at_utc = Column(DateTime(timezone=True), nullable=False)
    revoked_at_utc = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )

    __table_args__ = (
        Index(
            "ix_sessions_owner_id_expires_at_utc",
            "owner_id",
            "expires_at_utc",
        ),
    )


class InviteCode(PublicBase, TimestampMixin):
    __tablename__ = "invite_codes"

    id = Column(Integer, primary_key=True)
    code_hash = Column(String(64), nullable=False, unique=True)
    created_by_owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    claimed_by_owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at_utc = Column(DateTime(timezone=True), nullable=True)
    claimed_at_utc = Column(DateTime(timezone=True), nullable=True)
    enabled = Column(Boolean, nullable=False, server_default="true")


class ScheduledDigest(PublicBase, TimestampMixin):
    __tablename__ = "scheduled_digests"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    timezone = Column(String(64), nullable=False)
    weekday = Column(Integer, nullable=False, server_default="6")
    scheduled_local_time = Column(String(8), nullable=False)
    next_run_at_utc = Column(DateTime(timezone=True), nullable=True)
    enabled = Column(Boolean, nullable=False, server_default="false")

    __table_args__ = (
        CheckConstraint(
            "weekday >= 0 AND weekday <= 6",
            name="weekday_range",
        ),
        UniqueConstraint("owner_id", name="uq_scheduled_digests_owner_id"),
        Index(
            "ix_scheduled_digests_owner_id_enabled_next_run_at_utc",
            "owner_id",
            "enabled",
            "next_run_at_utc",
        ),
        Index(
            "ix_scheduled_digests_enabled_next_run_at_utc",
            "enabled",
            "next_run_at_utc",
        ),
    )


class DigestDelivery(PublicBase, TimestampMixin):
    __tablename__ = "digest_deliveries"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    scheduled_digest_id = Column(
        Integer,
        ForeignKey("scheduled_digests.id", ondelete="CASCADE"),
        nullable=False,
    )
    scheduled_occurrence_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
    )
    digest_week_start = Column(Date, nullable=False)
    idempotency_key = Column(String(128), nullable=False, unique=True)
    status = Column(String(24), nullable=False, server_default="pending")
    delivered_at_utc = Column(DateTime(timezone=True), nullable=True)
    last_error_category = Column(String(64), nullable=True)
    attempt_count = Column(Integer, nullable=False, server_default="0")
    next_attempt_at_utc = Column(DateTime(timezone=True), nullable=True)
    claimed_at_utc = Column(DateTime(timezone=True), nullable=True)
    lease_expires_at_utc = Column(DateTime(timezone=True), nullable=True)
    telegram_message_id = Column(BigInteger, nullable=True)
    message_text = Column(Text, nullable=True)
    payload_snapshot = Column(JSON, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "digest_week_start",
            name="uq_digest_deliveries_owner_week",
        ),
        CheckConstraint(
            "status IN "
            "('pending', 'claimed', 'sent', 'failed', 'dead_letter', 'cancelled')",
            name="status_supported",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="attempt_count_nonnegative",
        ),
        Index(
            "ix_digest_deliveries_owner_id_digest_week_start",
            "owner_id",
            "digest_week_start",
        ),
        Index(
            "ix_digest_deliveries_status_next_attempt_at_utc",
            "status",
            "next_attempt_at_utc",
        ),
    )


class AccountExportRequest(PublicBase, TimestampMixin):
    __tablename__ = "account_export_requests"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    status = Column(String(24), nullable=False, server_default="pending")
    requested_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    completed_at_utc = Column(DateTime(timezone=True), nullable=True)
    expires_at_utc = Column(DateTime(timezone=True), nullable=True)
    object_key = Column(String(512), nullable=True)
    last_error_category = Column(String(64), nullable=True)

    __table_args__ = (
        Index(
            "ix_account_export_requests_owner_id_requested_at_utc",
            "owner_id",
            "requested_at_utc",
        ),
    )


class ProcessedTelegramUpdate(PublicBase):
    __tablename__ = "telegram_update_receipts"

    id = Column(Integer, primary_key=True)
    update_id = Column(BigInteger, nullable=False, unique=True)
    status = Column(String(32), nullable=False, server_default="processing")
    received_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    completed_at = Column(DateTime(timezone=True), nullable=True)
    retry_count = Column(Integer, nullable=False, server_default="0")
    error_category = Column(String(64), nullable=True)
    # Raw update held only while processing is in flight, so an interrupted
    # turn can be replayed. Cleared on completion or permanent failure.
    payload = Column(JSON, nullable=True)

    __table_args__ = (
        Index(
            "ix_telegram_update_receipts_status_received_at",
            "status",
            "received_at",
        ),
    )


class RateLimitBucket(PublicBase):
    __tablename__ = "api_rate_limit_buckets"

    id = Column(Integer, primary_key=True)
    subject_key = Column(String(128), nullable=False)
    scope = Column(String(64), nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=False)
    request_count = Column(Integer, nullable=False, server_default="0")
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )

    __table_args__ = (
        UniqueConstraint(
            "subject_key",
            "scope",
            "window_start",
            name="uq_rate_limit_subject_scope_window",
        ),
        Index(
            "ix_rate_limit_buckets_subject_key_scope_window_start",
            "subject_key",
            "scope",
            "window_start",
        ),
    )


class WorkerHeartbeat(PublicBase):
    """Content-free worker liveness and throughput state."""

    __tablename__ = "worker_heartbeats"

    id = Column(Integer, primary_key=True)
    worker_name = Column(String(64), nullable=False)
    instance_id = Column(String(128), nullable=False)
    status = Column(String(24), nullable=False, server_default="running")
    started_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    last_seen_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    processed_total = Column(Integer, nullable=False, server_default="0")
    last_error_category = Column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "worker_name",
            "instance_id",
            name="uq_worker_heartbeats_worker_instance",
        ),
        CheckConstraint(
            "status IN ('starting', 'running', 'stopping', 'stopped', 'failed')",
            name="status_supported",
        ),
        Index(
            "ix_worker_heartbeats_worker_name_last_seen_at_utc",
            "worker_name",
            "last_seen_at_utc",
        ),
    )


class AccountDeletionAudit(PublicBase):
    """Pseudonymous operational proof without retaining Telegram identity."""

    __tablename__ = "account_deletion_audits"

    id = Column(Integer, primary_key=True)
    deletion_id = Column(String(64), nullable=False, unique=True)
    identity_hash = Column(String(64), nullable=False, unique=True)
    deleted_at_utc = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    legacy_rows_removed = Column(Integer, nullable=False, server_default="0")


class AgentRun(PublicBase):
    """Content-free audit envelope for one bounded assistant turn."""

    __tablename__ = "agent_runs"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider = Column(String(32), nullable=False)
    model = Column(String(128), nullable=False)
    status = Column(String(24), nullable=False, server_default="processing")
    input_hash = Column(String(64), nullable=False)
    original_update_id = Column(BigInteger, nullable=False)
    safe_error_category = Column(String(64), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    completed_at_utc = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('processing', 'completed', 'clarification', "
            "'confirmation', 'disambiguation', 'rejected', 'failed')",
            name="status_supported",
        ),
        Index(
            "ix_agent_runs_owner_id_created_at",
            "owner_id",
            "created_at",
        ),
    )


class AgentAction(PublicBase):
    """Safe action metadata; raw prompts and model reasoning are not retained."""

    __tablename__ = "agent_actions"

    id = Column(Integer, primary_key=True)
    run_id = Column(
        Integer,
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    action_type = Column(String(48), nullable=False)
    status = Column(String(24), nullable=False)
    idempotency_key = Column(String(160), nullable=False)
    record_type = Column(String(32), nullable=True)
    record_id = Column(Integer, nullable=True)
    argument_fields = Column(JSON, nullable=False, server_default="[]")
    safe_error_category = Column(String(64), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=utc_timestamp(),
    )
    completed_at_utc = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('proposed', 'executed', 'clarification', "
            "'confirmation_required', 'rejected', 'failed', 'cancelled')",
            name="status_supported",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_agent_actions_owner_id_idempotency_key",
        ),
        Index(
            "ix_agent_actions_owner_id_created_at",
            "owner_id",
            "created_at",
        ),
    )


class AgentPendingAction(PublicBase, TimestampMixin):
    """Durable, tenant-owned clarification or confirmation state."""

    __tablename__ = "agent_pending_actions"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id = Column(
        Integer,
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    action_type = Column(String(48), nullable=False)
    state = Column(String(24), nullable=False)
    proposed_arguments = Column(JSON, nullable=False, server_default="{}")
    missing_fields = Column(JSON, nullable=False, server_default="[]")
    prompt = Column(String(1000), nullable=False)
    original_update_id = Column(BigInteger, nullable=False)
    idempotency_key = Column(String(160), nullable=False)
    expires_at_utc = Column(DateTime(timezone=True), nullable=False)
    resolved_at_utc = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "state IN ('clarification', 'confirmation', 'disambiguation', "
            "'executed', 'cancelled', 'expired')",
            name="state_supported",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_agent_pending_actions_owner_id_idempotency_key",
        ),
        Index(
            "ix_agent_pending_actions_owner_id_state_expires",
            "owner_id",
            "state",
            "expires_at_utc",
        ),
    )
