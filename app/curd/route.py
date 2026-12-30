from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.assessment import Assignment
from app.models.route import RouteLog
from app.schema.route import RouteLogCreate


async def get_by_id(
    db: AsyncSession,
    route_id: int,
) -> RouteLog | None:
    stmt = (
        select(RouteLog)
        .options(selectinload(RouteLog.assignment))
        .where(RouteLog.route_id == route_id)
    )
    result = await db.execute(stmt)
    return result.unique().scalar_one_or_none()


async def get_all(
    db: AsyncSession,
    *,
    skip: int = 0,
    limit: int = 100,
    assignment_id: int | None = None,
) -> list[RouteLog]:
    stmt = (
        select(RouteLog)
        .options(selectinload(RouteLog.assignment))
        .order_by(RouteLog.created_at.desc())
        .offset(skip)
        .limit(limit)
    )

    if assignment_id is not None:
        stmt = stmt.where(RouteLog.assignment_id == assignment_id)

    result = await db.execute(stmt)
    return list(result.unique().scalars().all())


async def create(
    db: AsyncSession,
    payload: RouteLogCreate,
) -> RouteLog:
    assignment = await db.get(Assignment, payload.assignment_id)
    if assignment is None:
        raise ValueError("Assignment does not exist")

    route = RouteLog(**payload.model_dump())
    db.add(route)

    # The route insert is flushed only after the parent assignment is verified.
    await db.flush()

    created = await get_by_id(db, route.route_id)
    if created is None:
        raise RuntimeError("Route was flushed but could not be loaded")
    return created