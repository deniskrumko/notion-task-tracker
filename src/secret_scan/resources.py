from pydantic import BaseModel, Field


class Finding(BaseModel):
    """Secret and source location reported by Gitleaks."""

    file: str = Field(alias="File")
    rule: str = Field(alias="RuleID")
    secret: str = Field(alias="Secret")
    start_line: int = Field(alias="StartLine")
    end_line: int = Field(alias="EndLine")
