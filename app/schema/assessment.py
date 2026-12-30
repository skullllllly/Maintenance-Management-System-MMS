from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.assessment import AssignmentStatus
from app.schema.user import UserRead


class AssignmentBase(BaseModel):
    ticket_id: int
    technician_id: int
    assigned_by_ai: bool = True
    ai_score_ranking: float | None = Field(default=None, ge=0)
    assignment_status: AssignmentStatus = AssignmentStatus.PENDING


class AssignmentCreate(AssignmentBase):
    """Bind a technician to a ticket."""


class AssignmentUpdate(BaseModel):
    technician_id: int | None = None
    assigned_by_ai: bool | None = None
    ai_score_ranking: float | None = Field(default=None, ge=0)
    assignment_status: AssignmentStatus | None = None
    completed_at: datetime | None = None


class AssignmentRead(AssignmentBase):
    model_config = ConfigDict(from_attributes=True)

    assignment_id: int
    assigned_at: datetime
    completed_at: datetime | None
    technician: UserRead


# Compatibility aliases for existing API imports.
AssessmentBase = AssignmentBase
AssessmentCreate = AssignmentCreate
AssessmentUpdate = AssignmentUpdate
AssessmentRead = AssignmentRead