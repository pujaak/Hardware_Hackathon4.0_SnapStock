from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


class ItemCreate(BaseModel):
    tag_id: str = Field(..., min_length=1, max_length=64, examples=["A101"])
    name: str = Field(..., min_length=1, max_length=100, examples=["Steel Bolt M8"])
    current_qty: int = Field(0, ge=0, examples=[20])
    min_qty: int = Field(5, ge=0, examples=[5])

    @field_validator("tag_id")
    @classmethod
    def clean_tag_id(cls, v: str) -> str:
        # RFID readers sometimes send lowercase or trailing spaces; standardize to UPPERCASE
        cleaned = v.strip().upper()
        if not cleaned:
            raise ValueError("tag_id cannot be blank")
        return cleaned

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("name cannot be blank")
        return cleaned


class ScanIn(BaseModel):
    tag_id: str = Field(..., min_length=1, max_length=64, examples=["A101"])
    action: Literal["in", "out"] = Field(..., examples=["out"])
    qty: int = Field(..., gt=0, le=100000, examples=[3])
    device_id: str = Field("esp32-node-1", min_length=1, max_length=64)
    event_id: Optional[str] = Field(None, max_length=64, examples=["scan-0001"])

    @field_validator("tag_id")
    @classmethod
    def clean_tag_id(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not cleaned:
            raise ValueError("tag_id cannot be blank")
        return cleaned

    @field_validator("event_id")
    @classmethod
    def clean_event_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class C5ScanIn(BaseModel):
    uid: str = Field(..., min_length=1, max_length=64)
    direction: Literal["IN", "OUT"]
    ts: int = Field(0, ge=0)
    device: str = Field("", max_length=64)

    @field_validator("uid")
    @classmethod
    def clean_uid(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not cleaned:
            raise ValueError("uid cannot be blank")
        return cleaned


class AutomationRulePatch(BaseModel):
    enabled: Optional[bool] = None
    threshold: Optional[float] = Field(None, ge=0)
    description: Optional[str] = Field(None, max_length=500)

    @model_validator(mode="after")
    def require_update(self):
        if self.enabled is None and self.threshold is None and self.description is None:
            raise ValueError("At least one rule field must be provided.")
        return self


class ManualTriggerIn(BaseModel):
    device_id: str = Field("cam-01", min_length=1, max_length=64)
    tag_id: Optional[str] = Field(None, max_length=64)
    scan_id: Optional[int] = Field(None, gt=0)
    ttl: Optional[int] = Field(None, ge=1, le=3600)

    @field_validator("tag_id")
    @classmethod
    def clean_tag_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None