"""V1 internal communication contracts; these are not A2A wire models."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Stored in the existing outbox envelope so disabling Super-link holds queued
# work without querying optional tables in an ordinary installation.
DISPATCH_MARKER = "[super-link-dispatch-v1]\n"


class DeliveryContent(BaseModel):
    """Self-contained text only until the attachment publication adapter lands.

    Text may describe evidence, but no path/URL is automatically read or granted to
    the recipient. Inspection is still required before any execution acceptance.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    body: str = Field(min_length=1, max_length=64_000)
    requests_execution: bool = False

    @field_validator("body")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("empty_delivery")
        return value


class EvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    rel_path: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class EvidenceDelivery(BaseModel):
    """V2 explicitly names final UTF-8 outputs to snapshot after worker exit."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal[2] = 2
    body: str = Field(min_length=1, max_length=64_000)
    requests_execution: bool = False
    artifacts: list[EvidenceReference] = Field(max_length=4)

    @field_validator("body")
    @classmethod
    def nonblank(cls, value: str) -> str:
        return DeliveryContent.nonblank(value)


class EvidencePackageRef(BaseModel):
    """Reference to one fixed, host-prepared package; never a path or URL."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    package_id: uuid.UUID
    package_version: int = Field(ge=1, le=1)
    package_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("package_id", mode="before")
    @classmethod
    def accept_wire_uuid(cls, value: object) -> object:
        """Accept the canonical UUID string that JSON and the database carry.

        ``strict=True`` alone would reject every stored or transmitted v3
        content, because ``json`` has no UUID type. Only a syntactically legal
        UUID string is converted; anything else still fails validation.
        """
        if isinstance(value, uuid.UUID):
            return value
        if isinstance(value, str):
            try:
                return uuid.UUID(value)
            except ValueError as exc:
                raise ValueError("invalid_package_id") from exc
        return value


class EvidenceGap(BaseModel):
    """One explicit, bounded hole in what the package can support."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    code: Literal[
        "missing_source",
        "unreadable_source",
        "unsupported_source_kind",
        "claim_unverified",
        "stale_data",
        "scope_limited",
    ]
    detail: str = Field(min_length=1, max_length=300)


class PackageDelivery(BaseModel):
    """V3: body + at most one bounded host-prepared package + declaration.

    ``declaration`` states what the delivery claims about its own materials:

    * ``materials_support`` — the body's conclusions are backed by the referenced
      package; a package is required.
    * ``independent_verification`` — the materials are independently checkable
      receipts or originals, so every package item must be
      ``tool_receipt_fragment`` or ``original``; a package is required.
    * ``no_material_facts`` — the body asserts no fact that needs material
      support and implies no evidence; the package may be omitted, and it must
      not be used as a fallback after preparation fails.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal[3] = 3
    body: str = Field(min_length=1, max_length=64_000)
    requests_execution: bool = False
    declaration: Literal["materials_support", "independent_verification", "no_material_facts"]
    package: EvidencePackageRef | None = None
    gaps: list[EvidenceGap] = Field(default_factory=list, max_length=4)

    @field_validator("body")
    @classmethod
    def nonblank(cls, value: str) -> str:
        return DeliveryContent.nonblank(value)


class _KnownVersion(BaseModel):
    """Guard model: unknown ``schema_version`` must fail, never fall back to v1."""

    model_config = ConfigDict(extra="ignore", strict=True)
    schema_version: Literal[1, 2, 3] = 1


Delivery = DeliveryContent | EvidenceDelivery | PackageDelivery


def parse_content(value: dict) -> Delivery:
    _KnownVersion.model_validate(value)
    if value.get("schema_version") == 3:
        return PackageDelivery.model_validate(value)
    if value.get("schema_version") == 2:
        return EvidenceDelivery.model_validate(value)
    return DeliveryContent.model_validate(value)


def content_digest(content: Delivery) -> str:
    # UUIDs (v3 package references) are canonicalised to their string form so the
    # same content always yields the same digest on registration and receipt.
    payload = json.dumps(content.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SenderBinding:
    """Trusted host identity, never constructed from model-supplied owner fields."""

    user_id: uuid.UUID
    space_id: uuid.UUID
    participant_id: uuid.UUID
    run_id: uuid.UUID


@dataclass(frozen=True)
class Pair:
    space_id: uuid.UUID
    team_id: uuid.UUID
    team_session_id: uuid.UUID
    single_id: uuid.UUID
    single_session_id: uuid.UUID


class CollaborationError(ValueError):
    """Stable error code, with no credentials or peer content attached.

    ``detail`` may carry only small, stable, content-free fields (an index, a
    limit, a frozen reason). The channel forwards it verbatim.
    """

    def __init__(self, code: str, detail: dict | None = None) -> None:
        super().__init__(code)
        self.detail: dict = detail or {}
