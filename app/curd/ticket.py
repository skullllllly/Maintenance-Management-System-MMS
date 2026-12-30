from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.curd.coordinates import validate_coordinate_pair
from app.models.category import TicketCategory
from app.models.ticket import MaintenanceTicket
from app.models.user import User
from app.schema.ticket import TicketCreate, TicketUpdate


def _ticket_query():
    return (
        select(MaintenanceTicket)
        .options(
            selectinload(MaintenanceTicket.category),
            selectinload(MaintenanceTicket.reporter),
            selectinload(MaintenanceTicket.assigned_technician),
            selectinload(MaintenanceTicket.assessment),
        )
    )


async def get_by_id(
    db: AsyncSession,
    ticket_id: int,
) -> MaintenanceTicket | None:
    result = await db.execute(
        _ticket_query().where(MaintenanceTicket.ticket_id == ticket_id)
    )
    return result.unique().scalar_one_or_none()


async def get_all(
    db: AsyncSession,
    *,
    skip: int = 0,
    limit: int = 100,
    category_id: int | None = None,
    reporter_id: int | None = None,
    assigned_technician_id: int | None = None,
) -> list[MaintenanceTicket]:
    stmt = (
        _ticket_query()
        .order_by(MaintenanceTicket.created_at.desc())
        .offset(skip)
        .limit(limit)
    )

    if category_id is not None:
        stmt = stmt.where(MaintenanceTicket.category_id == category_id)
    if reporter_id is not None:
        stmt = stmt.where(MaintenanceTicket.reporter_id == reporter_id)
    if assigned_technician_id is not None:
        stmt = stmt.where(
            MaintenanceTicket.assigned_technician_id == assigned_technician_id
        )

    result = await db.execute(stmt)
    return list(result.unique().scalars().all())


async def create(
    db: AsyncSession,
    payload: TicketCreate,
) -> MaintenanceTicket:
    if await db.get(TicketCategory, payload.category_id) is None:
        raise ValueError("Category does not exist")
    if await db.get(User, payload.reporter_id) is None:
        raise ValueError("Reporter does not exist")

    validate_coordinate_pair(payload.latitude, payload.longitude)

    ticket = MaintenanceTicket(**payload.model_dump())
    db.add(ticket)
    await db.flush()

    created = await get_by_id(db, ticket.ticket_id)
    if created is None:
        raise RuntimeError("Ticket was flushed but could not be loaded")
    return created


async def update(
    db: AsyncSession,
    ticket_id: int,
    payload: TicketUpdate,
) -> MaintenanceTicket | None:
    ticket = await db.get(MaintenanceTicket, ticket_id)
    if ticket is None:
        return None

    data = payload.model_dump(exclude_unset=True)
    if not data:
        return await get_by_id(db, ticket_id)

    if data.get("category_id") is not None:
        if await db.get(TicketCategory, data["category_id"]) is None:
            raise ValueError("Category does not exist")

    technician_id = data.get("assigned_technician_id")
    if technician_id is not None and await db.get(User, technician_id) is None:
        raise ValueError("Assigned technician does not exist")

    latitude = data.get("latitude", ticket.latitude)
    longitude = data.get("longitude", ticket.longitude)
    validate_coordinate_pair(latitude, longitude)

    for field, value in data.items():
        setattr(ticket, field, value)

    await db.flush()
    return await get_by_id(db, ticket_id)