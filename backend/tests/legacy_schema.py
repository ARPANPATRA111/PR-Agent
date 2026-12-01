"""Legacy v1 table definitions, kept only to test that account deletion
purges leftover v1 rows. Production code no longer maps these tables."""

from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class UserDB(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(Integer, unique=True, nullable=False, index=True)
    username = Column(String(255), nullable=True)
    first_name = Column(String(255), nullable=False)
    last_name = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_active = Column(DateTime, default=datetime.utcnow)
    streak = Column(Integer, default=0)
    total_entries = Column(Integer, default=0)
    preferences = Column(JSON, default=dict)

    raw_entries = relationship("RawEntryDB", back_populates="user")
    daily_summaries = relationship("DailySummaryDB", back_populates="user")
    weekly_summaries = relationship("WeeklySummaryDB", back_populates="user")
    posts = relationship("LinkedInPostDB", back_populates="user")


class RawEntryDB(Base):
    __tablename__ = "raw_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    telegram_message_id = Column(Integer, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    audio_file_id = Column(String(255), nullable=False)
    audio_duration = Column(Integer, nullable=False)
    transcript = Column(Text, nullable=False)

    user = relationship("UserDB", back_populates="raw_entries")
    structured_entry = relationship(
        "StructuredEntryDB", back_populates="raw_entry", uselist=False
    )


class StructuredEntryDB(Base):
    __tablename__ = "structured_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    raw_entry_id = Column(
        Integer, ForeignKey("raw_entries.id"), nullable=False, unique=True
    )
    category = Column(String(50), nullable=False, index=True)
    activities = Column(JSON, default=list)
    blockers = Column(JSON, default=list)
    accomplishments = Column(JSON, default=list)
    learnings = Column(JSON, default=list)
    summary = Column(Text, nullable=False)
    keywords = Column(JSON, default=list)
    sentiment = Column(String(50), nullable=True)

    raw_entry = relationship("RawEntryDB", back_populates="structured_entry")


class DailySummaryDB(Base):
    __tablename__ = "daily_summaries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    date = Column(DateTime, nullable=False, index=True)
    entries_count = Column(Integer, default=0)
    categories = Column(JSON, default=list)
    achievements = Column(JSON, default=list)
    learnings = Column(JSON, default=list)
    blockers_resolved = Column(JSON, default=list)
    blockers_pending = Column(JSON, default=list)
    reflection = Column(Text, nullable=False)
    themes = Column(JSON, default=list)
    productivity_score = Column(Float, nullable=True)

    user = relationship("UserDB", back_populates="daily_summaries")


class WeeklySummaryDB(Base):
    __tablename__ = "weekly_summaries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    week_start = Column(DateTime, nullable=False, index=True)
    week_end = Column(DateTime, nullable=False)
    daily_summary_ids = Column(JSON, default=list)
    total_entries = Column(Integer, default=0)
    main_themes = Column(JSON, default=list)
    accomplishments = Column(JSON, default=list)
    learnings = Column(JSON, default=list)
    trends = Column(JSON, default=dict)
    comparison_with_previous = Column(Text, nullable=True)

    user = relationship("UserDB", back_populates="weekly_summaries")
    posts = relationship("LinkedInPostDB", back_populates="weekly_summary")


class LinkedInPostDB(Base):
    __tablename__ = "linkedin_posts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    weekly_summary_id = Column(
        Integer, ForeignKey("weekly_summaries.id"), nullable=True
    )
    tone = Column(String(50), nullable=False)
    content = Column(Text, nullable=False)
    status = Column(String(50), default="draft")
    created_at = Column(DateTime, default=datetime.utcnow)
    edited_content = Column(Text, nullable=True)
    published_at = Column(DateTime, nullable=True)
    linkedin_url = Column(String(500), nullable=True)
    week_number = Column(Integer, nullable=True)
    version = Column(Integer, default=1)

    user = relationship("UserDB", back_populates="posts")
    weekly_summary = relationship("WeeklySummaryDB", back_populates="posts")


class NudgeLogDB(Base):
    __tablename__ = "nudge_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(Integer, nullable=False, index=True)
    sent_at = Column(DateTime, default=datetime.utcnow)
    nudge_type = Column(String(50), nullable=False)
    message = Column(Text, nullable=True)


class PostedReportDB(Base):
    __tablename__ = "posted_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    week_number = Column(Integer, nullable=False, index=True)
    content = Column(Text, nullable=False)
    published_at = Column(DateTime, default=datetime.utcnow)
    linkedin_url = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    content_cutoff_date = Column(DateTime, nullable=True)

    user = relationship("UserDB")


class SearchableEntryDB(Base):
    __tablename__ = "searchable_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    entry_id = Column(Integer, nullable=False, index=True)
    telegram_id = Column(Integer, nullable=False, index=True)
    content = Column(Text, nullable=False)
    keywords = Column(Text, nullable=True)
    metadata_json = Column(JSON, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)


class SearchablePostDB(Base):
    __tablename__ = "searchable_posts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    post_id = Column(Integer, nullable=False, index=True)
    telegram_id = Column(Integer, nullable=False, index=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class GoalDB(Base):
    """User goals for tracking progress"""

    __tablename__ = "goals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(
        Integer, ForeignKey("users.telegram_id"), nullable=False, index=True
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    target_date = Column(DateTime, nullable=True)
    status = Column(
        String(50), default="active"
    )  # active, completed, paused, abandoned
    progress = Column(Integer, default=0)  # 0-100
    sub_tasks = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("UserDB")


class ReportFeedbackDB(Base):
    """Self-reflection feedback on generated reports"""

    __tablename__ = "report_feedback"

    id = Column(Integer, primary_key=True, autoincrement=True)
    report_type = Column(String(50), nullable=False)  # daily, weekly, linkedin
    report_id = Column(Integer, nullable=False, index=True)
    clarity_score = Column(Integer, nullable=False)  # 1-10
    suggestions = Column(JSON, default=list)
    applied_improvements = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.utcnow)
