from pydantic import BaseModel, Field, StringConstraints
from typing_extensions import Annotated


class GroupRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    member_ids: list[str] = Field(default=[], max_length=1000)


class GroupView(BaseModel):
    group_id: str
    name: str
    member_ids: list[str]


class GroupListResponse(BaseModel):
    enabled: bool
    groups: list[GroupView]
