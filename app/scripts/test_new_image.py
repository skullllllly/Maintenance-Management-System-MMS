import argparse
import asyncio
import json
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.db.session import async_session
from app.models.ticket import MaintenanceTicket
from app.models.ticket_image import TicketImage
from app.services.minio_client import minio_client


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    image_source = parser.add_mutually_exclusive_group(required=True)
    image_source.add_argument("--image", type=Path)
    image_source.add_argument("--directory", type=Path)
    parser.add_argument("--ticket-id", required=True, type=int)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    return parser.parse_args()


async def test_image(
    client: httpx.AsyncClient,
    image_path: Path,
    ticket_id: int,
) -> dict:
    content_type, _ = mimetypes.guess_type(image_path.name)
    if content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise ValueError(f"Unsupported image type: {content_type}")

    with image_path.open("rb") as image_file:
        upload_response = await client.post(
            "/ticket-image",
            data={"ticket_id": str(ticket_id)},
            files={
                "file": (
                    image_path.name,
                    image_file,
                    content_type,
                )
            },
        )
    upload_response.raise_for_status()
    uploaded = upload_response.json()
    image_id = int(uploaded["image_id"])

    inference_response = await client.get(
        f"/ticket-image/{image_id}/defect-classification"
    )
    inference_response.raise_for_status()
    prediction = inference_response.json()

    probabilities = prediction["probabilities"]
    if not probabilities:
        raise AssertionError("Inference returned no class probabilities.")
    if abs(sum(probabilities.values()) - 1.0) > 1e-5:
        raise AssertionError(f"Probabilities do not sum to 1: {probabilities}")
    if prediction["predicted_class"] != max(probabilities, key=probabilities.get):
        raise AssertionError("Predicted class does not match the highest probability.")

    async with async_session() as db:
        row = await db.get(TicketImage, image_id)
        if row is None:
            raise AssertionError(f"No TicketImage row for image_id={image_id}.")
        if row.ticket_id != ticket_id:
            raise AssertionError("TicketImage ticket_id does not match the upload.")
        if row.minio_object_name != uploaded["minio_object_name"]:
            raise AssertionError("MinIO object key does not match the upload response.")
        if not isinstance(row.cnn_features, list) or len(row.cnn_features) != 2048:
            raise AssertionError("TicketImage does not contain 2048 CNN features.")
        if row.predicted_class != prediction["predicted_class"]:
            raise AssertionError("Persisted predicted class does not match inference.")
        if row.inference_training_hash != prediction["training_hash"]:
            raise AssertionError("Persisted training_hash does not match inference.")

    object_stat = await minio_client.client.stat_object(
        settings.MINIO_BUCKET_NAME,
        uploaded["minio_object_name"],
    )
    if object_stat.size != image_path.stat().st_size:
        raise AssertionError("MinIO object size differs from the uploaded image.")

    url = urlsplit(uploaded["file_url"])
    return {
        "image": image_path.name,
        "image_id": image_id,
        "ticket_id": row.ticket_id,
        "minio_bucket": settings.MINIO_BUCKET_NAME,
        "minio_object_name": row.minio_object_name,
        "file_url_host": url.netloc,
        "cnn_feature_count": len(row.cnn_features),
        "predicted_class": prediction["predicted_class"],
        "confidence": prediction["confidence"],
        "probabilities": probabilities,
        "needs_review": prediction["needs_review"],
        "model_version": prediction["model_version"],
        "training_hash": prediction["training_hash"],
        "minio_object_size": object_stat.size,
        "defect_label": row.defect_label,
    }


async def run(args: argparse.Namespace) -> None:
    async with async_session() as db:
        ticket = await db.get(MaintenanceTicket, args.ticket_id)
        if ticket is None:
            raise ValueError(
                f"Ticket {args.ticket_id} does not exist in PostgreSQL. "
                "Create a ticket first and pass its ID with --ticket-id."
            )

    if args.image:
        image_paths = [args.image.resolve(strict=True)]
        if not image_paths[0].is_file():
            raise ValueError(f"Image path is not a file: {image_paths[0]}")
    else:
        directory = args.directory.resolve(strict=True)
        if not directory.is_dir():
            raise ValueError(f"Image directory is not a directory: {directory}")
        supported_extensions = {".jpg", ".jpeg", ".png", ".webp"}
        image_paths = sorted(
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in supported_extensions
        )
        if not image_paths:
            raise ValueError(f"No supported images found in {directory}")

    results = []
    async with httpx.AsyncClient(
        base_url=args.base_url.rstrip("/"),
        timeout=120.0,
    ) as client:
        for image_path in image_paths:
            result = await test_image(client, image_path, args.ticket_id)
            results.append(result)
            print(json.dumps(result, indent=2))

    print(f"Verified {len(results)} image(s): MinIO objects, PostgreSQL rows, and predictions.")


if __name__ == "__main__":
    asyncio.run(run(parse_args()))