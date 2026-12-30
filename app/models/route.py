from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Integer,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base

if TYPE_CHECKING:
    from app.models.assessment import Assignment


class RouteLog(Base):
    __tablename__ = "route_logs"
    __table_args__ = (
        CheckConstraint(
            "origin_latitude BETWEEN -90 AND 90",
            name="ck_route_logs_origin_latitude_range",
        ),
        CheckConstraint(
            "origin_longitude BETWEEN -180 AND 180",
            name="ck_route_logs_origin_longitude_range",
        ),
        CheckConstraint(
            "destination_latitude BETWEEN -90 AND 90",
            name="ck_route_logs_destination_latitude_range",
        ),
        CheckConstraint(
            "destination_longitude BETWEEN -180 AND 180",
            name="ck_route_logs_destination_longitude_range",
        ),
        CheckConstraint(
            "estimated_distance_km >= 0",
            name="ck_route_logs_estimated_distance_nonnegative",
        ),
        CheckConstraint(
            "estimated_distance_minutes >= 0",
            name="ck_route_logs_estimated_minutes_nonnegative",
        ),
        CheckConstraint(
            "actual_duration_minutes IS NULL OR actual_duration_minutes >= 0",
            name="ck_route_logs_actual_minutes_nonnegative",
        ),
    )

    route_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    assignment_id: Mapped[int] = mapped_column(
        ForeignKey("assignments.assignment_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    origin_latitude: Mapped[float] = mapped_column(Double, nullable=False)
    origin_longitude: Mapped[float] = mapped_column(Double, nullable=False)
    destination_latitude: Mapped[float] = mapped_column(Double, nullable=False)
    destination_longitude: Mapped[float] = mapped_column(Double, nullable=False)
    estimated_distance_km: Mapped[float] = mapped_column(Double, nullable=False)
    estimated_distance_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    actual_duration_minutes: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    assignment: Mapped["Assignment"] = relationship(
        "Assignment",
        back_populates="routes",
    )


# Compatibility alias for existing imports.
RoutLog = RouteLog