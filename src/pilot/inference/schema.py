"""Typed wire contract between the browser worker and the inference gateway. The worker can send ONLY these fields (extra=forbid): no prompt, no system text,
no model name, no options, no URLs. The gateway owns the system prompt, the model, the schema and every limit."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing_extensions import Annotated

S60 = Annotated[str, StringConstraints(max_length=60)]
S80 = Annotated[str, StringConstraints(max_length=80)]
S120 = Annotated[str, StringConstraints(max_length=120)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WireTask(_Strict):
    authorised_action: Literal["click", "fill", "select", "read"]
    purpose: S120
    expected_section: Optional[S80] = None
    expected_field: Optional[S80] = None
    expected_input_type: Optional[S60] = None
    must_not_be: list[S60] = Field(default_factory=list, max_length=8)
    business_object: Optional[S80] = None


class WireCandidate(_Strict):
    id: Annotated[str, StringConstraints(pattern=r"^c\d{1,3}$")]
    role: S60 = ""
    type: S60 = ""
    name: S80 = ""
    label: S80 = ""
    section: S80 = ""
    near: list[S60] = Field(default_factory=list, max_length=3)
    row: Optional[S120] = None


class SelectRequest(_Strict):
    task: WireTask
    candidates: list[WireCandidate] = Field(min_length=1, max_length=8)


class SelectResponse(_Strict):
    cid: str
    action_class: str = ""
    ambiguous: bool = False
    reason: str = ""
    model: str = ""
    digest: str = ""
    ms: int = 0
