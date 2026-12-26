from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Persona(BaseModel):
    """An ICP (Ideal Customer Profile) that argues in the focus group."""

    id: str
    name: str
    description: str
    weight: float
    normalized_weight: float = 0.0


class Candidate(BaseModel):
    """One option under evaluation (e.g. a brand name)."""

    name: str


class ScoringCategory(BaseModel):
    """One side score the critic gives every option (ADR-0009)."""

    model_config = ConfigDict(frozen=True)  # the defaults are shared between configs

    id: str = Field(pattern=r"^[a-z0-9_]+$", description="Key of the score: lowercase letters, digits, underscores")
    label: Text = Field(description="Name shown to people")
    description: Text = Field(description="What a high score means")


DEFAULT_SCORING_CATEGORIES = (
    ScoringCategory(
        id="scope_coverage",
        label="Scope Coverage",
        description="A high score means the option covers everything being offered, now and as it grows.",
    ),
    ScoringCategory(
        id="corporate_safety",
        label="Corporate Safety",
        description="A high score means business buyers would accept it without legal, reputational or trust concerns.",
    ),
    ScoringCategory(
        id="modern_edge",
        label="Modern Edge",
        description="A high score means it feels current and distinctive rather than dated or generic.",
    ),
    ScoringCategory(
        id="storytelling_value",
        label="Storytelling Value",
        description="A high score means it gives people a clear and memorable story to tell.",
    ),
)


class SimulationConfig(BaseModel):
    company_context: str
    framework_description: str
    candidates: list[Candidate] = Field(min_length=2, max_length=5)
    personas: list[Persona] = Field(min_length=1, max_length=5)
    phase1_turns_per_persona: int = 1
    phase3_rounds: int = 2
    model_name: str | None = None
    scoring_categories: list[ScoringCategory] = Field(
        default_factory=lambda: list(DEFAULT_SCORING_CATEGORIES),
        min_length=1,
        max_length=6,
        description="What the critic scores each option on. Leave out for the default four, written for names.",
    )

    @field_validator("scoring_categories")
    @classmethod
    def unique_category_ids(cls, categories: list[ScoringCategory]) -> list[ScoringCategory]:
        ids = [c.id for c in categories]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"scoring category id(s) used more than once: {', '.join(map(repr, repeated))}")
        return categories

    @model_validator(mode="after")
    def normalize_weights(self) -> "SimulationConfig":
        total = sum(p.weight for p in self.personas)
        if total <= 0:
            raise ValueError("persona weights must sum to a positive number")
        for p in self.personas:
            p.normalized_weight = p.weight / total
        return self
