"""SQLAlchemy models mirroring the current jobs.json / gallery.json /
logs.json / mj_credits.json shapes (see app.py's load_*/save_* functions).
Fresh schema — no migration of existing JSON data."""
from sqlalchemy import JSON, Boolean, Column, Float, Integer, String, Text

from db import Base


class Job(Base):
    __tablename__ = "jobs"

    id = Column(String, primary_key=True)
    created_at = Column(String, nullable=False)
    status = Column(String, nullable=False, default="queued")
    name = Column(String, default="")
    description = Column(String, default="")
    settings = Column(JSON, default=dict)
    raw_text = Column(Text, default="")
    all_prompts = Column(JSON, default=list)
    total = Column(Integer, default=0)
    done = Column(Integer, default=0)
    stopped_reason = Column(String, default="")
    celery_task_id = Column(String, nullable=True)


class GalleryGroup(Base):
    __tablename__ = "gallery_groups"

    id = Column(String, primary_key=True)
    prompt = Column(Text, default="")
    date = Column(String, nullable=False)
    attachment_url = Column(String, default="")
    grid_message_id = Column(String, default="")
    discord_deleted = Column(Boolean, default=False)
    preview_expired = Column(Boolean, default=False)
    thumbnails = Column(JSON, default=list)


class LogEntry(Base):
    __tablename__ = "log_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    msg = Column(Text, nullable=False)
    level = Column(String, default="info")
    time = Column(String, nullable=False)
    date = Column(String, nullable=False)


class MjCredits(Base):
    __tablename__ = "mj_credits"

    id = Column(Integer, primary_key=True)
    fast_hours = Column(Float, nullable=True)
    relax_hours = Column(Float, nullable=True)
    plan = Column(String, default="")
    mode = Column(String, default="fast")
    last_updated = Column(String, nullable=True)
    jobs_since_set = Column(Integer, default=0)
