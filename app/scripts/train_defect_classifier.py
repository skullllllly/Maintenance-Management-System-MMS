#pipeline  for train model after ectarct frature eith CNN and now implemnt XGboost tree split  

import argparse
import asyncio
import hashlib
import json
import logging
import os
import struct
import tempfile
from pathlib import Path
from typing import Sequence

import joblib
import numpy as np
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    log_loss,
)
from sklearn.preprocessing import LabelEncoder
from sklearn.utils.class_weight import compute_sample_weight
from sqlalchemy import select
from xgboost import XGBClassifier

from app.core.config import settings
from app.db.session import async_session
from app.ml_contract import FEATURE_DIMENSION, FEATURE_PIPELINE_VERSION
from app.models.defect_training_sample import DefectTrainingSample


logger = logging.getLogger(__name__)
FORMAT_VERSION = 1


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train and evaluate the XGBoost defect classifier."
    )
    parser.add_argument(
        "--dataset-version",
        default="processed-dataset-v1",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(settings.XGBOOST_MODEL_PATH),
    )
    parser.add_argument(
        "--model-version",
        default=settings.XGBOOST_MODEL_VERSION,
    )
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument(
        "--force",
        action="store_true",
        help="Train even if the existing artifact matches this dataset/config.",
    )
    return parser.parse_args()


def update_hash_text(digest: "hashlib._Hash", value: str) -> None:
    encoded = value.encode("utf-8")
    digest.update(struct.pack(">Q", len(encoded)))
    digest.update(encoded)


def calculate_training_hash(
    records: Sequence[DefectTrainingSample],
    *,
    dataset_version: str,
) -> str:
    """Hash ordered identifiers, labels, splits, tensor shapes, and little-endian f8 bytes."""
    digest = hashlib.sha256()
    digest.update(b"defect-training-dataset-v1\0")
    update_hash_text(digest, dataset_version)
    update_hash_text(digest, FEATURE_PIPELINE_VERSION)

    for record in records:
        update_hash_text(digest, str(record.image_id))
        update_hash_text(digest, record.relative_path)
        update_hash_text(digest, record.label)
        update_hash_text(digest, record.split)
        update_hash_text(digest, record.feature_pipeline_version)

        vector = np.asarray(record.cnn_features, dtype=np.float64)
        if vector.shape != (FEATURE_DIMENSION,):
            raise ValueError(
                f"Invalid feature shape for {record.relative_path}: {vector.shape}"
            )
        if not np.isfinite(vector).all():
            raise ValueError(
                f"Non-finite feature value for {record.relative_path}"
            )

        aligned = np.ascontiguousarray(vector, dtype=np.dtype("<f8"))
        digest.update(struct.pack(">I", aligned.ndim))
        for dimension in aligned.shape:
            digest.update(struct.pack(">Q", dimension))
        digest.update(aligned.tobytes(order="C"))

    return digest.hexdigest()


def training_config(random_state: int) -> dict[str, object]:
    return {
        "objective": "multi:softprob",
        "n_estimators": 500,
        "max_depth": 6,
        "learning_rate": 0.05,
        "min_child_weight": 1.0,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "reg_alpha": 0.0,
        "reg_lambda": 1.0,
        "eval_metric": "mlogloss",
        "random_state": random_state,
        "n_jobs": 4,
    }


def calculate_config_hash(config: dict[str, object]) -> str:
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


async def load_records(dataset_version: str) -> list[DefectTrainingSample]:
    async with async_session() as db:
        result = await db.execute(
            select(DefectTrainingSample)
            .where(DefectTrainingSample.dataset_version == dataset_version)
            .order_by(DefectTrainingSample.relative_path.asc())
        )
        return list(result.scalars().all())


def check_existing_artifact(
    output_path: Path,
    *,
    training_hash: str,
    config_hash: str,
    force: bool,
) -> bool:
    if force or not output_path.exists():
        return False

    # joblib/pickle artifacts must only be loaded from a trusted source.
    artifact = joblib.load(output_path)
    if not isinstance(artifact, dict):
        raise ValueError(f"Invalid classifier artifact: {output_path}")

    if (
        artifact.get("training_hash") == training_hash
        and artifact.get("training_config_hash") == config_hash
        and artifact.get("feature_pipeline_version") == FEATURE_PIPELINE_VERSION
    ):
        logger.info(
            "Skipping training: dataset and training config match artifact "
            "model_version=%s hash=%s",
            artifact.get("model_version"),
            training_hash,
        )
        return True

    return False


def train_and_evaluate(
    records: Sequence[DefectTrainingSample],
    *,
    random_state: int,
) -> tuple[XGBClassifier, list[str], dict[str, float]]:
    if not records:
        raise ValueError("No training samples found in PostgreSQL.")

    versions = {row.feature_pipeline_version for row in records}
    if versions != {FEATURE_PIPELINE_VERSION}:
        raise ValueError(
            f"Feature pipeline mismatch. Expected {FEATURE_PIPELINE_VERSION}; "
            f"found {sorted(versions)}"
        )

    labels_in_dataset = {row.label for row in records}
    train_rows = [row for row in records if row.split == "train"]
    test_rows = [row for row in records if row.split == "test"]

    if not train_rows or not test_rows:
        raise ValueError("Both train and test splits must contain samples.")

    train_labels = [row.label for row in train_rows]
    test_labels = [row.label for row in test_rows]

    if set(train_labels) != labels_in_dataset or set(test_labels) != labels_in_dataset:
        raise ValueError(
            "Every class must appear in both train and test splits. "
            f"Dataset={sorted(labels_in_dataset)}, "
            f"train={sorted(set(train_labels))}, "
            f"test={sorted(set(test_labels))}"
        )

    encoder = LabelEncoder()
    y_train = encoder.fit_transform(train_labels)
    y_test = encoder.transform(test_labels)
    classes = [str(label) for label in encoder.classes_]

    x_train = np.asarray(
        [row.cnn_features for row in train_rows],
        dtype=np.float32,
    )
    x_test = np.asarray(
        [row.cnn_features for row in test_rows],
        dtype=np.float32,
    )

    if x_train.shape != (len(train_rows), FEATURE_DIMENSION):
        raise ValueError(f"Invalid training matrix shape: {x_train.shape}")
    if x_test.shape != (len(test_rows), FEATURE_DIMENSION):
        raise ValueError(f"Invalid test matrix shape: {x_test.shape}")
    if not np.isfinite(x_train).all() or not np.isfinite(x_test).all():
        raise ValueError("Training or test features contain non-finite values.")

    config = training_config(random_state)
    classifier = XGBClassifier(
        **config,
        num_class=len(classes),
    )
    sample_weights = compute_sample_weight(
        class_weight="balanced",
        y=y_train,
    )
    classifier.fit(
        x_train,
        y_train,
        sample_weight=sample_weights,
        verbose=False,
    )

    probabilities = classifier.predict_proba(x_test)
    predicted = np.argmax(probabilities, axis=1)
    label_ids = np.arange(len(classes))

    metrics = {
        "accuracy": float(accuracy_score(y_test, predicted)),
        "balanced_accuracy": float(
            balanced_accuracy_score(y_test, predicted)
        ),
        "macro_f1": float(f1_score(y_test, predicted, average="macro")),
        "weighted_f1": float(
            f1_score(y_test, predicted, average="weighted")
        ),
        "log_loss": float(
            log_loss(y_test, probabilities, labels=label_ids)
        ),
    }

    print("Metrics:", json.dumps(metrics, indent=2))
    print(
        classification_report(
            y_test,
            predicted,
            labels=label_ids,
            target_names=classes,
            zero_division=0,
        )
    )
    print("Confusion matrix:")
    print(confusion_matrix(y_test, predicted, labels=label_ids))

    return classifier, classes, metrics


def save_artifact_atomically(
    artifact: dict[str, object],
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{output_path.stem}-",
            suffix=".tmp",
            dir=output_path.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)

        joblib.dump(artifact, temporary_path, compress=3)
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


async def run(args: argparse.Namespace) -> None:
    records = await load_records(args.dataset_version)

    if not records:
        raise ValueError(
            f"No rows found for dataset_version={args.dataset_version}"
        )

    training_hash = calculate_training_hash(
        records,
        dataset_version=args.dataset_version,
    )
    config = training_config(args.random_state)
    config_hash = calculate_config_hash(config)

    if check_existing_artifact(
        args.output,
        training_hash=training_hash,
        config_hash=config_hash,
        force=args.force,
    ):
        return

    classifier, classes, metrics = train_and_evaluate(
        records,
        random_state=args.random_state,
    )

    artifact: dict[str, object] = {
        "format_version": FORMAT_VERSION,
        "model_version": args.model_version,
        "model_family": "xgboost",
        "model": classifier,
        "classes": classes,
        "feature_dimension": FEATURE_DIMENSION,
        "feature_pipeline_version": FEATURE_PIPELINE_VERSION,
        "dataset_version": args.dataset_version,
        "training_hash": training_hash,
        "training_config": config,
        "training_config_hash": config_hash,
        "sample_count": len(records),
        "train_count": sum(row.split == "train" for row in records),
        "test_count": sum(row.split == "test" for row in records),
        "metrics": metrics,
    }

    save_artifact_atomically(artifact, args.output)
    logger.info(
        "Saved model artifact path=%s model_version=%s training_hash=%s",
        args.output,
        args.model_version,
        training_hash,
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(run(parse_arguments()))


if __name__ == "__main__":
    main()