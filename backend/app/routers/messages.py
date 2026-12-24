"""Routes: screening a message, and the reference data the forms use. Moved from app/main.py."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..deps import _explain, AnalyzeResponse, AssessmentView, explanation_source, ExplanationParts, Text
from ..detection import category_label
from ..generator import CITIES
from ..message_detection import assess_message, message_subject
from ..message_rules import MESSAGE_RULES, REVIEW_THRESHOLD as MESSAGE_REVIEW_THRESHOLD
from ..models import Category


router = APIRouter()

class CategoryOption(BaseModel):
    # ``value`` is the snake_case enum value to submit; it is never displayed.
    value: Category
    label: str


class CityOption(BaseModel):
    city: str
    state: str
    latitude: float
    longitude: float


class Reference(BaseModel):
    categories: list[CategoryOption]
    cities: list[CityOption]


class AnalyzeMessageRequest(BaseModel):
    """A message to screen: raw text, optionally opening with From, Reply-To and
    Subject header lines."""

    model_config = ConfigDict(extra="forbid")

    text: Text = Field(min_length=1, max_length=20_000)


@router.post("/analyze-message", response_model=AnalyzeResponse)
def analyze_message(
    request: AnalyzeMessageRequest,
    http_request: Request,
    explanation: bool = Query(True, description="Include a plain-English explanation."),
) -> AnalyzeResponse:
    """Score one message with the message rules. The response has the same shape
    as ``/analyze``: the same scoring, breakdown and explainer, with the message
    registry in place of the transaction registry."""
    assessment = assess_message(request.text)
    view = AssessmentView.of(assessment, MESSAGE_REVIEW_THRESHOLD, MESSAGE_RULES)
    if not explanation:
        return AnalyzeResponse(assessment=view)

    written = _explain(http_request, message_subject(request.text, MESSAGE_REVIEW_THRESHOLD), assessment, MESSAGE_RULES)
    return AnalyzeResponse(
        assessment=view,
        explanation=written.explanation,
        action=written.action,
        explanation_source=explanation_source(written),
        explanation_parts=ExplanationParts.of(written),
    )


@router.get("/reference", response_model=Reference)
def reference() -> Reference:
    """Choices for the analyze form, so the client keeps no copy of either list."""
    return Reference(
        categories=[CategoryOption(value=c.value, label=category_label(c)) for c in Category],
        cities=[
            CityOption(city=city, state=state, latitude=lat, longitude=lon)
            for city, state, lat, lon in CITIES
        ],
    )
