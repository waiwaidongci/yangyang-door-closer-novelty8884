from pydantic import BaseModel, ConfigDict, Field

from src.enums import ReceiptResult


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strata_count: int = Field(3, ge=1, le=8)
    per_stratum: int = Field(2, ge=1, le=50)
    slots_per_shift: int = Field(3, ge=1, le=12)
    seed: int | None = Field(None, ge=0, le=2**63 - 1)


class UrgentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    workstation: str = Field(min_length=1, max_length=48)
    note: str | None = Field(None, min_length=1, max_length=300)


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    result: ReceiptResult
    note: str | None = Field(None, min_length=1, max_length=300)
