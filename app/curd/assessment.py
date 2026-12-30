from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.assessment import Assignment
from app.models.ticket import MaintenanceTicket
from app.models.user import User
from app.schema.assessment import AssignmentCreate, AssignmentUpdate


def _assignment_query():
    return (
        select(Assignment)
        .options(
            selectinload(Assignment.ticket),
            selectinload(Assignment.technician),
        )
    )


async def get_by_id(
    db: AsyncSession,
    assignment_id: int,
) -> Assignment | None:
    result = await db.execute(
        _assignment_query().where(Assignment.assignment_id == assignment_id)
    )
    return result.unique().scalar_one_or_none()


async def get_all(
    db: AsyncSession,
    *,
    skip: int = 0,
    limit: int = 100,
    ticket_id: int | None = None,
    technician_id: int | None = None,
) -> list[Assignment]:
    stmt = (
        _assignment_query()
        .order_by(Assignment.assigned_at.desc())
        .offset(skip)
        .limit(limit)
    )

    if ticket_id is not None:
        stmt = stmt.where(Assignment.ticket_id == ticket_id)
    if technician_id is not None:
        stmt = stmt.where(Assignment.technician_id == technician_id)

    result = await db.execute(stmt)
    return list(result.unique().scalars().all())


async def create(
    db: AsyncSession,
    payload: AssignmentCreate,
) -> Assignment:
    if await db.get(MaintenanceTicket, payload.ticket_id) is None:
        raise ValueError("Ticket does not exist")
    if await db.get(User, payload.technician_id) is None:
        raise ValueError("Technician does not exist")

    existing = await db.execute(
        select(Assignment.assignment_id).where(
            Assignment.ticket_id == payload.ticket_id
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise ValueError("Ticket already has an assignment")

    assignment = Assignment(**payload.model_dump())
    db.add(assignment)

    # Persists the assignment row within the transaction and populates its ID.
    await db.flush()

    created = await get_by_id(db, assignment.assignment_id)
    if created is None:
        raise RuntimeError("Assignment was flushed but could not be loaded")
    return created


async def update(
    db: AsyncSession,
    assignment_id: int,
    payload: AssignmentUpdate,
) -> Assignment | None:
    assignment = await db.get(Assignment, assignment_id)
    if assignment is None:
        return None

    data = payload.model_dump(exclude_unset=True)
    if not data:
        return await get_by_id(db, assignment_id)

    technician_id = data.get("technician_id")
    if technician_id is not None and await db.get(User, technician_id) is None:
        raise ValueError("Technician does not exist")

    for field, value in data.items():
        setattr(assignment, field, value)

    await db.flush()
    return await get_by_id(db, assignment_id)