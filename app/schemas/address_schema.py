from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AddressCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "label": "Home",
                "full_name": "Suresh Inti",
                "phone": "+1 415 555 0198",
                "line1": "2214 SE Ash St",
                "line2": "Apt 2",
                "city": "Portland",
                "state": "OR",
                "zip": "97214",
                "country": "United States",
                "is_default": False,
            }
        }
    )

    label: str | None = Field(None, max_length=50, description="Address label, e.g. Home/Work")
    full_name: str = Field(..., min_length=1, max_length=120, description="Recipient full name")
    phone: str = Field(..., min_length=7, max_length=20, description="Contact phone")
    line1: str = Field(..., min_length=1, max_length=255, description="Address line 1")
    line2: str | None = Field(None, max_length=255, description="Address line 2")
    city: str = Field(..., min_length=1, max_length=100)
    state: str = Field(..., min_length=1, max_length=100)
    zip: str = Field(..., min_length=1, max_length=20, description="ZIP / postal code")
    country: str = Field(..., min_length=1, max_length=100)
    is_default: bool = Field(False, description="Set as the default address; unsets any other default.")


class AddressUpdate(BaseModel):
    """Only the fields sent change. A required field cannot be set to null."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"line2": "Flat 4B", "phone": "+91 98765 43210", "is_default": True}})

    label: str | None = Field(None, max_length=50, description="Address label, e.g. Home/Work. null clears it")
    full_name: str | None = Field(None, min_length=1, max_length=120)
    phone: str | None = Field(None, min_length=7, max_length=20)
    line1: str | None = Field(None, min_length=1, max_length=255)
    line2: str | None = Field(None, max_length=255, description="null clears it")
    city: str | None = Field(None, min_length=1, max_length=100)
    state: str | None = Field(None, min_length=1, max_length=100)
    zip: str | None = Field(None, min_length=1, max_length=20)
    country: str | None = Field(None, min_length=1, max_length=100)
    is_default: bool | None = Field(None, description="true makes it the default (the previous default is unset). false just unsets it")

    @model_validator(mode="after")
    def _required_not_null(self):
        for name in ("full_name", "phone", "line1", "city", "state", "zip", "country", "is_default"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class AddressDeleted(BaseModel):
    id: UUID
    deleted: bool = True
    new_default_id: UUID | None = Field(None, description="When the default address was deleted: the address that became the default (the most recently updated "
                                                          "remaining one). null when the deleted address was not the default, or none is left")


class AddressResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    label: str | None = None
    full_name: str
    phone: str
    line1: str
    line2: str | None = None
    city: str
    state: str
    zip: str
    country: str
    is_default: bool


class AddressListResponse(BaseModel):
    items: list[AddressResponse] = Field(default_factory=list)
