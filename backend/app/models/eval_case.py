from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class DownvotedAnswer(BaseModel):
    run_id: str
    question: str
    answer: str
    comment: str | None
    is_follow_up: bool
    asked_at: datetime | None


class DownvotedAnswersResponse(BaseModel):
    enabled: bool
    answers: list[DownvotedAnswer]


class EvalCaseRequest(BaseModel):
    """answerable=False: the documents don't say, so the right answer is to say so."""

    answerable: bool
    expected_answer: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def _answer_when_answerable(self) -> "EvalCaseRequest":
        self.expected_answer = self.expected_answer.strip() if self.answerable else ""
        if self.answerable and not self.expected_answer:
            raise ValueError("Write the correct answer.")
        return self


class EvalCaseView(BaseModel):
    run_id: str
    question: str
    answerable: bool
    expected_answer: str
    is_follow_up: bool
    created_at: datetime


class EvalCasesResponse(BaseModel):
    cases: list[EvalCaseView]
