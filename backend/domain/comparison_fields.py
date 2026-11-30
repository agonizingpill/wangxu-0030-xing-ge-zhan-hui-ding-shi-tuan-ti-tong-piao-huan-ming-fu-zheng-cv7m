"""Encode matching evidence without returning raw identity inputs to readers.

A faxed claim may omit fields. Missing evidence is skipped rather than treated
as disagreement, so comparisons only consume what was actually submitted.
"""
from difflib import SequenceMatcher
import re
import unicodedata
from typing import Optional

from pydantic import BaseModel, Field, model_validator

FIELD_NAMES = ("name", "origin", "contact_suffix")


class ClaimIdentity(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    origin: str = Field(min_length=2, max_length=60)
    contact_suffix: str = Field(pattern=r"^[0-9]{4}$")


class PartialClaim(BaseModel):
    """Fax evidence where any blank field is carried as ``None`` and skipped."""

    name: Optional[str] = Field(default=None, min_length=2, max_length=80)
    origin: Optional[str] = Field(default=None, min_length=2, max_length=60)
    contact_suffix: Optional[str] = Field(default=None, pattern=r"^[0-9]{4}$")

    @model_validator(mode="after")
    def require_something(self):
        if not any(getattr(self, field) is not None for field in FIELD_NAMES):
            raise ValueError("At least one identity field must be provided")
        return self

    def provided(self) -> tuple[str, ...]:
        return tuple(field for field in FIELD_NAMES if getattr(self, field) is not None)


FEATURES = ("name_agrees", "origin_agrees", "contact_agrees")


def normalize(value: Optional[str]) -> str:
    if value is None:
        return ""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def _field_agrees(field: str, evidence: PartialClaim, attendee: dict) -> Optional[bool]:
    value = getattr(evidence, field)
    if value is None:
        return None
    if field == "name":
        name = normalize(value)
        reference = normalize(attendee["name"])
        return bool(name and reference
                    and SequenceMatcher(None, name, reference, autojunk=False).ratio() >= .82)
    if field == "origin":
        return bool(normalize(value) and normalize(value) == normalize(attendee["origin"]))
    return value == attendee["contact_suffix"]


def partial_encoding(evidence: PartialClaim, attendee: dict) -> tuple[Optional[bool], ...]:
    """One entry per feature: ``True``/``False`` when provided, ``None`` when blank."""
    return tuple(_field_agrees(field, evidence, attendee) for field in FIELD_NAMES)


def encoding(evidence: ClaimIdentity, attendee: dict) -> tuple[bool, ...]:
    partial = PartialClaim(**evidence.model_dump())
    return tuple(result is True for result in partial_encoding(partial, attendee))
