import logging
import threading
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from pydantic import BaseModel, Field

from app.core.config import settings

logger = logging.getLogger(__name__)


class InternalTextPrediction(BaseModel):
    issue_category: str
    required_skill: str
    priority: str
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float]
    ambiguity_probability: float = Field(ge=0.0, le=1.0)
    needs_review: bool
    model_version: str
    dataset_version: str


class InternalTextClassifierError(RuntimeError):
    pass


class InternalTextClassifier:
    def __init__(self) -> None:
        self._artifact: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def initialize(self) -> None:
        with self._lock:
            if self._artifact is not None:
                return

            path = Path(settings.INTERNAL_TEXT_MODEL_PATH)
            if not path.is_file():
                raise InternalTextClassifierError(
                    f"Text classifier artifact not found: {path}"
                )

            # Load only artifacts created by your trusted training pipeline.
            artifact = joblib.load(path)
            required = {
                "format_version",
                "model_version",
                "dataset_version",
                "category_model",
                "ambiguity_model",
                "classes",
                "metadata",
                "min_confidence",
                "ambiguity_threshold",
            }
            if not isinstance(artifact, dict) or required - artifact.keys():
                raise InternalTextClassifierError("Invalid text model artifact.")
            if artifact["format_version"] != 1:
                raise InternalTextClassifierError("Unsupported text artifact version.")
            if not hasattr(artifact["category_model"], "predict_proba"):
                raise InternalTextClassifierError("Category model has no predict_proba.")
            if not hasattr(artifact["ambiguity_model"], "predict_proba"):
                raise InternalTextClassifierError("Ambiguity model has no predict_proba.")

            self._artifact = artifact
            logger.info(
                "Loaded internal text classifier model_version=%s dataset_version=%s",
                artifact["model_version"],
                artifact["dataset_version"],
            )

    def predict(self, description: str) -> InternalTextPrediction:
        artifact = self._artifact
        if artifact is None:
            raise InternalTextClassifierError("Text classifier is not initialized.")
        if not description.strip():
            raise ValueError("Description must not be blank.")

        try:
            model = artifact["category_model"]
            scores = np.asarray(model.predict_proba([description])[0], dtype=float)
            classes = [str(value) for value in model.classes_]
            ambiguity_model = artifact["ambiguity_model"]
            ambiguity_classes = [int(value) for value in ambiguity_model.classes_]
            ambiguity_scores = np.asarray(
                ambiguity_model.predict_proba([description])[0],
                dtype=float,
            )
        except Exception as exc:
            raise InternalTextClassifierError("Text inference failed.") from exc

        if (
            scores.shape != (len(classes),)
            or not np.isfinite(scores).all()
            or np.any(scores < 0)
            or not np.isclose(scores.sum(), 1.0, atol=1e-5)
        ):
            raise InternalTextClassifierError("Category model returned invalid scores.")

        probabilities = dict(zip(classes, map(float, scores), strict=True))
        category = max(probabilities, key=probabilities.get)
        metadata = artifact["metadata"].get(category)
        if metadata is None:
            # Unknown/unmodeled model output must not become an assignment.
            return InternalTextPrediction(
                issue_category=category,
                required_skill="",
                priority="MEDIUM",
                confidence=float(probabilities[category]),
                probabilities=probabilities,
                ambiguity_probability=1.0,
                needs_review=True,
                model_version=artifact["model_version"],
                dataset_version=artifact["dataset_version"],
            )

        ambiguity_probability = 0.0
        if 1 in ambiguity_classes:
            ambiguity_probability = float(
                ambiguity_scores[ambiguity_classes.index(1)]
            )

        confidence = float(probabilities[category])
        needs_review = (
            confidence < float(artifact["min_confidence"])
            or ambiguity_probability
            >= float(artifact["ambiguity_threshold"])
        )

        return InternalTextPrediction(
            issue_category=category,
            required_skill=metadata["required_skill"],
            priority=metadata["priority"].upper(),
            confidence=confidence,
            probabilities=probabilities,
            ambiguity_probability=ambiguity_probability,
            needs_review=needs_review,
            model_version=artifact["model_version"],
            dataset_version=artifact["dataset_version"],
        )


internal_text_classifier = InternalTextClassifier()