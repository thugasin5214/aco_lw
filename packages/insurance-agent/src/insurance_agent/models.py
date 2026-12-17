"""Explicit profiles, coverage scenarios and source-backed offers."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Profile(Model):
    province: Literal["ON"] = "ON"
    postal_code: str = ""
    effective_date: date
    # Provider-specific facts are retained verbatim. Missing facts remain unknown.
    applicant: dict = Field(default_factory=dict)
    drivers: list[dict] = Field(default_factory=list)
    vehicles: list[dict] = Field(default_factory=list)
    home: dict = Field(default_factory=dict)

    @field_validator("postal_code")
    @classmethod
    def postal(cls, value):
        import re

        value = value.upper().replace(" ", "")
        if value and not re.fullmatch(r"[KLMNP]\d[ABCEGHJ-NPRSTV-Z]\d[ABCEGHJ-NPRSTV-Z]\d", value):
            raise ValueError("Expected an Ontario postal code")
        return value

    def revision(self):
        raw = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()


class Scenario(Model):
    # A complete, user-approved coverage snapshot for each requested line.
    # Adapters must normalize offered coverage to these keys; omission is not equality.
    auto: dict = Field(default_factory=dict)
    home: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def nonempty(self):
        if not self.auto or not self.home:
            raise ValueError("Both auto and home coverage requirements are required")
        return self


class CaseInput(Model):
    synthetic: bool = False
    profile: Profile
    scenario: Scenario


class Quote(Model):
    id: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1)
    insurer: str = Field(min_length=1)
    profile_revision: str
    kind: Literal["auto", "home", "bundle"]
    status: Literal["estimate", "quoted", "needs_broker", "declined", "blocked"]
    currency: Literal["CAD"] = "CAD"
    effective_date: date
    term_months: Literal[12] = 12
    # Full first-year payable including tax and payment-plan fees, not monthly x 12.
    total_payable: Money | None = None
    all_costs_confirmed: bool = False
    payment_plan: Literal["annual", "monthly"] = "annual"
    standalone: bool = False
    conditions_confirmed: bool = False
    conditions: list[str] = Field(default_factory=list)
    auto: dict = Field(default_factory=dict)
    home: dict = Field(default_factory=dict)
    observed_at: datetime
    expires_at: datetime
    source_url: HttpUrl
    evidence: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def dates(self):
        if self.observed_at.utcoffset() is None or self.expires_at.utcoffset() is None:
            raise ValueError("Quote timestamps need a timezone")
        if self.expires_at <= self.observed_at:
            raise ValueError("Quote expiry must follow observation")
        return self
