from pydantic import BaseModel, Field


class ScorecardCandidateResult(BaseModel):
    candidate_name: str
    vectors: dict[str, int] = Field(
        description="1-10 scores keyed by scoring category id"
    )
    persona_ratings: dict[str, int] = Field(
        description="1-10 overall rating keyed by persona id"
    )


class ScorecardResponseSchema(BaseModel):
    candidates: list[ScorecardCandidateResult]
