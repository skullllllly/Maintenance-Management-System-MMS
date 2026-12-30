import logging
import math
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assessment import Assignment, AssignmentStatus
from app.models.route import RouteLog
from app.models.role import Role
from app.models.ticket import MaintenanceTicket, TicketStatus
from app.models.user import User

logger = logging.getLogger(__name__)

ACTIVE_ASSIGNMENT_STATUSES = (
    AssignmentStatus.PENDING.value,
    AssignmentStatus.ACCEPTED.value,
)


class PathfindingUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class PathCost:
    distance_km: float
    duration_minutes: int
    provider: str


class Pathfinder(Protocol):
    async def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
    ) -> PathCost: ...


def haversine_km(
    origin: tuple[float, float],
    destination: tuple[float, float],
) -> float:
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    return 6371.0088 * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


class HaversinePathfinder:
    def __init__(
        self,
        *,
        average_speed_kmh: float = 30.0,
        road_distance_factor: float = 1.25,
    ) -> None:
        if average_speed_kmh <= 0 or road_distance_factor < 1:
            raise ValueError("Invalid Haversine pathfinder configuration.")
        self.average_speed_kmh = average_speed_kmh
        self.road_distance_factor = road_distance_factor

    async def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
    ) -> PathCost:
        distance = haversine_km(origin, destination) * self.road_distance_factor
        minutes = math.ceil(distance / self.average_speed_kmh * 60)
        return PathCost(
            distance_km=distance,
            duration_minutes=minutes,
            provider="haversine-fallback",
        )


class PathCostService:
    def __init__(self, graph_pathfinder: Pathfinder | None = None) -> None:
        self.graph_pathfinder = graph_pathfinder
        self.fallback = HaversinePathfinder()

    async def estimate(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
    ) -> PathCost:
        if self.graph_pathfinder is not None:
            try:
                return await self.graph_pathfinder.estimate(origin, destination)
            except PathfindingUnavailable:
                logger.warning(
                    "Graph pathfinding unavailable; using Haversine fallback."
                )
        return await self.fallback.estimate(origin, destination)


path_cost_service = PathCostService(graph_pathfinder=None)


class NoTechnicianAvailable(RuntimeError):
    pass


async def assign_and_create_route_log(
    db: AsyncSession,
    *,
    ticket: MaintenanceTicket,
    required_skill: str,
    path_costs: PathCostService = path_cost_service,
) -> tuple[Assignment, PathCost]:
    if ticket.latitude is None or ticket.longitude is None:
        raise ValueError("Ticket coordinates are required for dispatch.")

    active_assignment_exists = exists(
        select(Assignment.assignment_id).where(
            Assignment.technician_id == User.user_id,
            Assignment.assignment_status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
    )

    stmt = (
        select(User)
        .join(Role, Role.id_role == User.id_role)
        .where(
            User.is_active.is_(True),
            Role.name_role == "technician",
            User.latitude.is_not(None),
            User.longitude.is_not(None),
            User.skills.contains([required_skill]),
            ~active_assignment_exists,
        )
        .with_for_update(of=User, skip_locked=True)
    )
    result = await db.execute(stmt)
    candidates = list(result.scalars().all())

    if not candidates:
        raise NoTechnicianAvailable(
            f"No available technician has skill {required_skill!r}."
        )

    destination = (ticket.latitude, ticket.longitude)
    ranked: list[tuple[int, float, int, User, PathCost]] = []

    for technician in candidates:
        if technician.latitude is None or technician.longitude is None:
            continue
        origin = (technician.latitude, technician.longitude)
        cost = await path_costs.estimate(origin, destination)
        ranked.append(
            (
                cost.duration_minutes,
                cost.distance_km,
                technician.user_id,
                technician,
                cost,
            )
        )

    if not ranked:
        raise NoTechnicianAvailable("No eligible technician has valid coordinates.")

    _, _, _, technician, cost = min(ranked, key=lambda row: row[:3])

    assignment = Assignment(
        ticket_id=ticket.ticket_id,
        technician_id=technician.user_id,
        assigned_by_ai=True,
        # Higher score means a shorter estimated travel duration.
        ai_score_ranking=1.0 / (1.0 + cost.duration_minutes),
        assignment_status=AssignmentStatus.PENDING.value,
    )
    db.add(assignment)

    # Flush inserts the assignment and obtains assignment_id before route creation.
    await db.flush()
    if assignment.assignment_id is None:
        raise RuntimeError("Assignment ID was not generated.")

    ticket.assigned_technician_id = technician.user_id
    ticket.ticket_status = TicketStatus.ASSIGNED.value

    # RouteLog is assignment-dependent; it is created only after the assignment flush.
    db.add(
        RouteLog(
            assignment_id=assignment.assignment_id,
            origin_latitude=technician.latitude,
            origin_longitude=technician.longitude,
            destination_latitude=ticket.latitude,
            destination_longitude=ticket.longitude,
            estimated_distance_km=cost.distance_km,
            estimated_distance_minutes=cost.duration_minutes,
        )
    )
    await db.flush()

    logger.info(
        "Assigned ticket_id=%s assignment_id=%s technician_id=%s path_provider=%s",
        ticket.ticket_id,
        assignment.assignment_id,
        technician.user_id,
        cost.provider,
    )
    return assignment, cost