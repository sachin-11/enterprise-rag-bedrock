from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class CreateTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class TokenView(BaseModel):
    token_id: str
    name: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None


class CreatedToken(TokenView):
    # Shown this once; it can't be read again.
    token: str


class TokenListResponse(BaseModel):
    enabled: bool
    tokens: list[TokenView]
