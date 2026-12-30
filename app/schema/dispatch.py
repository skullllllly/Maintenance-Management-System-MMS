from pydantic import BaseModel, ConfigDict, Field

from app.schema.coordinates import Latitude, Longitude


class DispatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticket_id: int
    ticket_status: str
    predicted_issue_category: str
    priority: str
    confidence: float = Field(ge=0.0, le=1.0)
    needs_review: bool
    assignment_id: int | None
    technician_id: int | None
    estimated_distance_km: float | None
    estimated_duration_minutes: int | None
    latitude: Latitude
    longitude: Longitude