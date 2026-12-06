from typing import Annotated

from pydantic import AfterValidator, BaseModel, EmailStr, Field

__all__ = [
    "AccessToken",
    "ForgotPasswordRequest",
    "NormalizedEmail",
    "Notice",
    "UserLogin",
    "normalize_email",
]


def normalize_email(value: str) -> str:
    """Account emails are matched case-insensitively and stored lowercase."""
    return value.strip().lower()


NormalizedEmail = Annotated[EmailStr, AfterValidator(normalize_email)]


class UserLogin(BaseModel):
    email: NormalizedEmail
    password: str
    remember_me: bool = False


class ForgotPasswordRequest(BaseModel):
    email: NormalizedEmail


class AccessToken(BaseModel):
    """A bearer token for a member whose credentials were just checked."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds the token lasts from now.")
    member_id: int
    session_expires_in: int | None = Field(
        default=None,
        description="Seconds until the browser's sign-in ends; absent for a "
        "token that no remembered session backs.",
    )


class Notice(BaseModel):
    """What an action did, in words for the member."""

    message: str
