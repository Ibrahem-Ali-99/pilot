"""Value sources: a reference into execution context, or a literal. Shared by the workflow contract and the transforms."""
from __future__ import annotations

from typing import Union

from pydantic import BaseModel, ConfigDict, Field


class Ref(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    ref: str = Field(pattern=r"^(input|steps)(\.[A-Za-z0-9_\-]+)+$")


class Lit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    literal: Union[str, int, float, bool, None, list, dict]


ValueSource = Union[Ref, Lit]
