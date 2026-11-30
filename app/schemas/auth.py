from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

LanguageCode = Literal["bn", "en"]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=72)


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=12, max_length=72)


class WSTicketResponse(BaseModel):
    ticket: str
    expires_in: int = 30
    scope: Literal["admin", "customer"]
    channels: list[str]


class LanguagePreferencesRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    preferred_language: LanguageCode | None = None
    admin_preferred_language: LanguageCode | None = None


class LanguagePreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferred_language: LanguageCode | None = None
    admin_preferred_language: LanguageCode | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "LanguagePreferencesUpdate":
        if not self.model_fields_set:
            raise ValueError("Provide at least one preference to update")
        return self
