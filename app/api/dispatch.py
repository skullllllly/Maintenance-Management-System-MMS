import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_active_user
from app.curd.ticket_image import create as create_ticket_image
from app.db.session import get_db
from app.models.category import TicketCategory
from app.models.ticket import MaintenanceTicket
from app.models.ticket_image import TicketImage
from app.models.user import User
from app.schema.dispatch import DispatchResponse
from app.schema.ticket_image import TicketImageCreate
from app.services.defect_classifier import (
    DefectClassifierError,
    defect_classifier,
)
from app.services.dispatch import (
    NoTechnicianAvailable,
    assign_and_create_route_log,
)
from app.services.image_processing import (
    ImageProcessingError,
    analyze_image,
    read_limited_upload,
)
from app.services.internal_text_classifier import (
    InternalTextClassifierError,
    internal_text_classifier,
)
from app.services.minio_client import minio_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dispatch", tags=["Dispatch"])

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/jpg"}
TEXT_MIN_CONFIDENCE = 0.60


@router.post("/tickets", response_model=DispatchResponse, status_code=201)
async def submit_and_dispatch_ticket(
    title: Annotated[str | None, Form(max_length=200)] = None,
    description: Annotated[str | None, Form()] = None,
    latitude: Annotated[float, Form(ge=-90, le=90)] = ...,
    longitude: Annotated[float, Form(ge=-180, le=180)] = ...,
    image: Annotated[UploadFile | None, File()] = None,
    db: AsyncSession = Depends(get_db),
    reporter: User = Depends(get_current_active_user),
) -> DispatchResponse:
    if not (description and description.strip()) and image is None:
        raise HTTPException(
            status_code=422,
            detail="Provide a text description, an image, or both.",
        )

    text_prediction = None
    visual_prediction = None
    processed_image = None
    image_bytes = None

    if description and description.strip():
        try:
            text_prediction = await asyncio.to_thread(
                internal_text_classifier.predict,
                description.strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except InternalTextClassifierError as exc:
            logger.exception("Internal text classification failed")
            raise HTTPException(
                status_code=503,
                detail="Internal text classifier is unavailable.",
            ) from exc

    if image is not None:
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(
                status_code=415,
                detail=f"Unsupported image content type: {image.content_type}",
            )
        try:
            image_bytes = await read_limited_upload(image)
            processed_image = await analyze_image(image_bytes)
            visual_prediction = await asyncio.to_thread(
                defect_classifier.predict,
                image_id=0,  # Replaced with the persisted image_id below.
                cnn_features=processed_image.cnn_features,
            )
        except ImageProcessingError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except DefectClassifierError as exc:
            logger.exception("Visual classification failed")
            raise HTTPException(
                status_code=503,
                detail="Visual defect classifier is unavailable.",
            ) from exc
        finally:
            await image.close()

    if visual_prediction is not None:
        visual_metadata = VISUAL_DISPATCH[visual_prediction.predicted_class]
        category_name = visual_metadata["category_name"]
        required_skill = visual_metadata["required_skill"]
        priority = visual_metadata["priority"]
        confidence = visual_prediction.confidence
        category_name_for_response = visual_prediction.predicted_class
        needs_review = (
            visual_prediction.needs_review
            or confidence < 0.65
            or visual_prediction.predicted_class == "normal"
        )
        source = "visual"

        if text_prediction is not None:
            text_category = text_prediction.issue_category
            if text_category != category_name:
                # The two classifiers do not share a common label ontology.
                # Until an explicit crosswalk is defined, disagreement is review-only.
                needs_review = True
    else:
        assert text_prediction is not None
        category_name = text_prediction.issue_category
        required_skill = text_prediction.required_skill
        priority = text_prediction.priority
        confidence = text_prediction.confidence
        category_name_for_response = text_prediction.issue_category
        needs_review = (
            text_prediction.needs_review
            or confidence < TEXT_MIN_CONFIDENCE
            or not required_skill
        )
        source = "internal_text"

    category_result = await db.execute(
        select(TicketCategory).where(TicketCategory.category_name == category_name)
    )
    category = category_result.scalar_one_or_none()
    if category is None:
        logger.error("Dispatch category is not seeded: %s", category_name)
        raise HTTPException(
            status_code=500,
            detail="Required dispatch category is not configured.",
        )

    ticket = MaintenanceTicket(
        title=(title or f"Vehicle defect: {category_name_for_response}")[:200],
        description=(
            description.strip()
            if description and description.strip()
            else f"Image-only defect report: {category_name_for_response}"
        ),
        category_id=category.category_id,
        reporter_id=reporter.user_id,
        priority_level=priority,
        latitude=latitude,
        longitude=longitude,
        classification_source=source,
        predicted_issue_category=category_name_for_response,
        classifier_confidence=confidence,
        classifier_model_version=(
            visual_prediction.model_version
            if visual_prediction is not None
            else text_prediction.model_version
        ),
        dataset_version=(
            visual_prediction.training_hash
            if visual_prediction is not None
            else text_prediction.dataset_version
        ),
        required_skill=required_skill,
        needs_review=needs_review,
    )
    db.add(ticket)
    await db.flush()

    if image is not None and processed_image is not None and image_bytes is not None:
        object_name, file_url = await minio_client.upload_ticket_image(
            ticket_id=ticket.ticket_id,
            image_bytes=image_bytes,
            content_type=image.content_type,
        )
        image_row = await create_ticket_image(
            db,
            TicketImageCreate(
                ticket_id=ticket.ticket_id,
                minio_object_name=object_name,
                file_url=file_url,
                blur_variance=processed_image.blur_variance,
                is_blurry=processed_image.is_blurry,
                cnn_features=processed_image.cnn_features,
                processing_status="COMPLETED",
            ),
        )
        if visual_prediction is not None:
            image_row.predicted_class = visual_prediction.predicted_class
            image_row.prediction_confidence = visual_prediction.confidence
            image_row.prediction_probabilities = visual_prediction.probabilities
            image_row.inference_model_version = visual_prediction.model_version
            image_row.inference_training_hash = visual_prediction.training_hash
            await db.flush()

    assignment_id = None
    technician_id = None
    distance_km = None
    duration_minutes = None

    if not needs_review:
        try:
            assignment, cost = await assign_and_create_route_log(
                db,
                ticket=ticket,
                required_skill=required_skill,
            )
        except NoTechnicianAvailable:
            # Preserve the ticket as OPEN; do not fabricate an assignment.
            logger.warning(
                "No eligible technician for ticket_id=%s skill=%s",
                ticket.ticket_id,
                required_skill,
            )
        else:
            assignment_id = assignment.assignment_id
            technician_id = assignment.technician_id
            distance_km = cost.distance_km
            duration_minutes = cost.duration_minutes

    return DispatchResponse(
        ticket_id=ticket.ticket_id,
        ticket_status=ticket.ticket_status,
        predicted_issue_category=category_name_for_response,
        priority=priority,
        confidence=confidence,
        needs_review=needs_review,
        assignment_id=assignment_id,
        technician_id=technician_id,
        estimated_distance_km=distance_km,
        estimated_duration_minutes=duration_minutes,
        latitude=latitude,
        longitude=longitude,
    )