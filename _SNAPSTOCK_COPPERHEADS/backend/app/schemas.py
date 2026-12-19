from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator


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