"""Reusable Address Book / Recipient Presets stored in .state/contacts.json."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from globalwits_mcp.config import get_settings
from globalwits_mcp.mailer import parse_recipients


class ContactGroup(BaseModel):
    """A named recipient preset (person or team) that can be inserted into To / CC / Split fields."""

    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    name: str = Field(min_length=1, max_length=80)
    emails: list[str] = Field(min_length=1)
    notes: str = Field(default="", max_length=240)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Group name cannot be empty.")
        return s

    @field_validator("emails", mode="before")
    @classmethod
    def _check_emails(cls, v: Any) -> list[str]:
        parsed = parse_recipients(v)
        if not parsed:
            raise ValueError("Add at least one email address.")
        return parsed

    @field_validator("notes")
    @classmethod
    def _clean_notes(cls, v: str) -> str:
        return (v or "").strip()

    def public(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _store_path() -> Path:
    return get_settings().state_dir / "contacts.json"


def load_contacts() -> dict[str, ContactGroup]:
    path = _store_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, ContactGroup] = {}
    for cid, item in (raw if isinstance(raw, dict) else {}).items():
        try:
            g = ContactGroup.model_validate({**item, "id": cid})
            out[g.id] = g
        except Exception:
            continue
    return out


def _save_all(items: dict[str, ContactGroup]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({k: v.model_dump(mode="json") for k, v in items.items()}, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def list_contacts() -> list[dict[str, Any]]:
    return [g.public() for g in sorted(load_contacts().values(), key=lambda g: g.name.lower())]


def upsert_contact(data: dict[str, Any], contact_id: str | None = None) -> ContactGroup:
    items = load_contacts()
    if contact_id:
        if contact_id not in items:
            raise KeyError(contact_id)
        payload = {**items[contact_id].model_dump(), **data, "id": contact_id}
    else:
        payload = {k: v for k, v in data.items() if k != "id"}
    group = ContactGroup.model_validate(payload)
    items[group.id] = group
    _save_all(items)
    return group


def delete_contact(contact_id: str) -> bool:
    items = load_contacts()
    if contact_id not in items:
        return False
    del items[contact_id]
    _save_all(items)
    return True
