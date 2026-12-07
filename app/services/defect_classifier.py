import logging
import threading
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from pydantic import BaseModel

from app.core.config import settings
from app.ml_contract import FEATURE_DIMENSION, FEATURE_PIPELINE_VERSION

logger = logging.getLogger(__name__)


class DefectPrediction(BaseModel):
    image_id: int
    predicted_class: str
    confidence: float
    probabilities: dict[str, float]
    needs_review: bool
    model_version: str
    training_hash: str


class DefectClassifierError(RuntimeError):
    pass


class DefectClassifier:
    def __init__(self) -> None:
        self._artifact: dict[str, Any] | None = None
        self._load_lock = threading.Lock()

    def initialize(self) -> None:
        with self._load_lock:
            if self._artifact is not None:
                return

            path = Path(settings.XGBOOST_MODEL_PATH)
            if not path.is_file():
                raise DefectClassifierError(f"Classifier artifact not found: {path}")

            try:
                # Only load a trusted artifact: joblib uses pickle serialization.
                artifact = joblib.load(path)
            except Exception as exc:
                raise DefectClassifierError(
                    f"Could not load classifier artifact: {path}"
                ) from exc

            required = {
                "format_version",
                "model_version",
                "model",
                "classes",
                "feature_dimension",
                "feature_pipeline_version",
                "training_hash",
            }
            if not isinstance(artifact, dict):
                raise DefectClassifierError("Classifier artifact must be a dict.")

            missing = required - artifact.keys()
            if missing:
                raise DefectClassifierError(
                    f"Classifier artifact is missing keys: {sorted(missing)}"
                )

            if artifact["format_version"] != 1:
                raise DefectClassifierError(
                    f"Unsupported artifact format: {artifact['format_version']}"
                )

            if artifact["feature_dimension"] != FEATURE_DIMENSION:
                raise DefectClassifierError(
                    "Artifact feature dimension does not match the application."
                )

            if settings.ML_FEATURE_DIMENSION != FEATURE_DIMENSION:
                raise DefectClassifierError(
                    "ML_FEATURE_DIMENSION does not match the feature pipeline."
                )

            if artifact["feature_pipeline_version"] != FEATURE_PIPELINE_VERSION:
                raise DefectClassifierError(
                    "Artifact feature pipeline does not match the application."
                )

            classes = artifact["classes"]
            if (
                not isinstance(classes, list)
                or len(classes) < 2
                or len(set(classes)) != len(classes)
            ):
                raise DefectClassifierError("Invalid classifier class list.")

            if not hasattr(artifact["model"], "predict_proba"):
                raise DefectClassifierError("Classifier does not support predict_proba.")

            self._artifact = artifact
            logger.info(
                "Loaded classifier model_version=%s feature_dimension=%d "
                "classes=%s training_hash=%s",
                artifact["model_version"],
                artifact["feature_dimension"],
                classes,
                artifact["training_hash"],
            )

    def predict(
        self,
        *,
        image_id: int,
        cnn_features: list[float],
    ) -> DefectPrediction:
        artifact = self._artifact
        if artifact is None:
            raise DefectClassifierError("Defect classifier is not initialized.")

        features = np.asarray(cnn_features, dtype=np.float32)
        if features.shape != (FEATURE_DIMENSION,):
            raise DefectClassifierError(
                f"Expected {FEATURE_DIMENSION} features; got {features.shape}."
            )
        if not np.isfinite(features).all():
            raise DefectClassifierError("Features contain non-finite values.")

        try:
            scores = np.asarray(
                artifact["model"].predict_proba(features.reshape(1, -1))[0],
                dtype=np.float64,
            )
        except Exception as exc:
            raise DefectClassifierError("XGBoost inference failed.") from exc

        classes = artifact["classes"]
        if scores.shape != (len(classes),):
            raise DefectClassifierError(
                "Model probability count does not match artifact classes."
            )
        if (
            not np.isfinite(scores).all()
            or np.any(scores < 0.0)
            or not np.isclose(scores.sum(), 1.0, atol=1e-5)
        ):
            raise DefectClassifierError("Model returned invalid probabilities.")

        probabilities = {
            str(label): float(score)
            for label, score in zip(classes, scores, strict=True)
        }
        predicted_class = max(probabilities, key=probabilities.get)
        confidence = probabilities[predicted_class]

        return DefectPrediction(
            image_id=image_id,
            predicted_class=predicted_class,
            confidence=confidence,
            probabilities=probabilities,
            needs_review=confidence < settings.ML_MIN_PROBABILITY,
            model_version=str(artifact["model_version"]),
            training_hash=str(artifact["training_hash"]),
        )


defect_classifier = DefectClassifier()