"""SQLAlchemy declarative base for FocusPaw persistence models."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class for ORM tables."""
