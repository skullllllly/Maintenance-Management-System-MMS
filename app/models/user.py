from app.db.session import Base

from datetime import datetime
from typing import TYPE_CHECKING
from sqlalchemy import Boolean,DateTime,String,ForeignKey,func,CheckConstraint,Double,text
from sqlalchemy.orm import Mapped,mapped_column,relationship
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from app.models.role import Role
    from app.models.ticket import MaintenanceTicket
    from app.models.maintenance_log import MaintenanceLog
    from app.models.ticket_status_history import TicketStatusHistory
    from app.models.assessment import Assessment

    from app.models.assessment import Assignment

class User(Base):
    """people who log in :client,technicians,dispatchers,admins."""

    __tablename__="users"
    __table_args__ = (
    CheckConstraint(
        "(latitude IS NULL AND longitude IS NULL) "
        "OR (latitude IS NOT NULL AND longitude IS NOT NULL)",
        name="ck_users_coordinate_pair",
    ),
    CheckConstraint(
        "latitude IS NULL OR latitude BETWEEN -90 AND 90",
        name="ck_users_latitude_range",
    ),
    CheckConstraint(
        "longitude IS NULL OR longitude BETWEEN -180 AND 180",
        name="ck_users_longitude_range",
    ),
)

    user_id:Mapped[int]=mapped_column(primary_key=True)
    full_name:Mapped[str]=mapped_column(String(100),nullable=False)
    
    skills:Mapped[list[str]]=mapped_column(JSONB,
    nullable=False,
    default=list,
    server_default=text("'[]'::jsonb"),
    )
    email:Mapped[str]=mapped_column(String(150),unique=True,nullable=False,index=True)
    password_hash:Mapped[str]=mapped_column(String(255),nullable=False)
    phone_number:Mapped[str]=mapped_column(String(20),unique=True,nullable=False)
    id_role:Mapped[int]=mapped_column( ForeignKey("roles.id_role",ondelete="RESTRICT") , nullable=False,index=True)
    is_active:Mapped[bool]=mapped_column(Boolean,nullable=False,default=True,server_default="true")
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),nullable=False,server_default=func.now(),)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),nullable=False,server_default=func.now(),onupdate=func.now())


    latitude: Mapped[float | None] = mapped_column(Double, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Double, nullable=True)

    role:Mapped["Role"]=relationship("Role",back_populates="users",)
    reported_tickets:Mapped[list["MaintenanceTicket"]]=relationship(
        "MaintenanceTicket",foreign_keys="[MaintenanceTicket.reporter_id]",back_populates="reporter"
    )
    assigned_tickets:Mapped[list["MaintenanceTicket"]]=relationship("MaintenanceTicket",foreign_keys="[MaintenanceTicket.assigned_technician_id]",back_populates="assigned_technician")

    status_changes:Mapped[list["TicketStatusHistory"]]=relationship("TicketStatusHistory",back_populates="changed_by")
    maintenance_logs:Mapped[list["MaintenanceLog"]]=relationship("MaintenanceLog",back_populates="technician")
    assessments: Mapped[list["Assessment"]] = relationship(
        "Assessment",
        back_populates="technician",
    )

    assessments: Mapped[list["Assignment"]] = relationship(
    "Assignment",
    back_populates="technician",
    )