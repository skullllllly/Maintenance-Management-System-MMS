from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import joblib
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline


REQUIRED_COLUMNS = {
    "description",
    "issue_category",
    "priority",
    "required_skill",
    "is_ambiguous",
}
PRIORITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
FORMAT_VERSION = 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, default=Path("data_internal_defects.csv"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("models/internal_text_classifier.joblib"),
    )
    parser.add_argument("--test-size", type=float, default=0.2)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--min-confidence", type=float, default=0.60)
    parser.add_argument("--ambiguity-threshold", type=float, default=0.50)
    return parser.parse_args()


def build_pipeline() -> Pipeline:
    return Pipeline(
        steps=[
            (
                "tfidf",
                TfidfVectorizer(
                    lowercase=True,
                    strip_accents="unicode",
                    ngram_range=(1, 2),
                    min_df=1,
                    sublinear_tf=True,
                ),
            ),
            (
                "classifier",
                LogisticRegression(
                    max_iter=2000,
                    class_weight="balanced",
                    random_state=42,
                ),
            ),
        ]
    )


def main() -> None:
    args = parse_args()
    if not args.csv.is_file():
        raise FileNotFoundError(f"CSV file not found: {args.csv}")
    if not 0.0 < args.test_size < 0.5:
        raise ValueError("--test-size must be between 0 and 0.5")

    raw_bytes = args.csv.read_bytes()
    dataset_hash = hashlib.sha256(raw_bytes).hexdigest()

    # Strict decoding is intentional: do not train on replacement characters.
    try:
        data = pd.read_csv(args.csv, encoding="utf-8-sig", encoding_errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{args.csv} is not valid UTF-8; repair/re-export it before training."
        ) from exc

    missing_columns = REQUIRED_COLUMNS - set(data.columns)
    if missing_columns:
        raise ValueError(f"Missing CSV columns: {sorted(missing_columns)}")

    data = data[list(REQUIRED_COLUMNS)].copy()
    for column in ("description", "issue_category", "priority", "required_skill"):
        data[column] = data[column].astype("string").str.strip()

    before = len(data)
    data = data.dropna(subset=list(REQUIRED_COLUMNS))
    data = data[
        data["description"].ne("")
        & data["issue_category"].ne("")
        & data["priority"].ne("")
        & data["required_skill"].ne("")
    ].copy()
    print(f"Dropped {before - len(data)} rows with missing/blank required values.")

    if data.empty:
        raise ValueError("No valid training rows remain.")

    data["issue_category"] = data["issue_category"].str.lower()
    data["priority"] = data["priority"].str.lower()
    data["required_skill"] = data["required_skill"].str.lower()

    unknown_priorities = set(data["priority"]) - set(PRIORITY_RANK)
    if unknown_priorities:
        raise ValueError(f"Unknown priority values: {sorted(unknown_priorities)}")

    ambiguous = (
        data["is_ambiguous"]
        .astype("string")
        .str.strip()
        .str.lower()
        .map({"1": 1, "true": 1, "yes": 1, "0": 0, "false": 0, "no": 0})
    )
    if ambiguous.isna().any():
        raise ValueError("is_ambiguous must contain only 0/1, true/false, or yes/no.")
    data["is_ambiguous"] = ambiguous.astype("int64")

    # Catch encoding damage rather than letting it become training data.
    replacement_rows = data["description"].str.contains("\ufffd", regex=False)
    if replacement_rows.any():
        raise ValueError(
            f"{int(replacement_rows.sum())} descriptions contain Unicode "
            "replacement characters; repair the source CSV."
        )

    skill_counts = data.groupby("issue_category")["required_skill"].nunique()
    if (skill_counts != 1).any():
        invalid = skill_counts[skill_counts != 1].index.tolist()
        raise ValueError(
            f"Each issue_category must map to exactly one required_skill: {invalid}"
        )

    labels = data["issue_category"]
    class_counts = labels.value_counts().sort_index()
    print("Category counts:")
    print(class_counts.to_string())
    print("Priority counts:")
    print(data["priority"].value_counts().sort_index().to_string())
    print("Ambiguity counts:")
    print(data["is_ambiguous"].value_counts().sort_index().to_string())

    if class_counts.min() < 2:
        raise ValueError("Every category needs at least two rows for stratification.")

    x_train, x_test, y_train, y_test, amb_train, amb_test, train_idx, _ = (
        train_test_split(
            data["description"],
            labels,
            data["is_ambiguous"],
            data.index,
            test_size=args.test_size,
            random_state=args.random_state,
            stratify=labels,
        )
    )

    if amb_train.nunique() < 2:
        raise ValueError(
            "Training split has only one ambiguity class; collect more data."
        )

    category_model = build_pipeline()
    category_model.fit(x_train, y_train)

    ambiguity_model = build_pipeline()
    ambiguity_model.fit(x_train, amb_train)

    category_predictions = category_model.predict(x_test)
    print(
        "Category accuracy:",
        round(accuracy_score(y_test, category_predictions), 4),
    )
    print("Category macro-F1:", round(f1_score(y_test, category_predictions, average="macro"), 4))
    print(
        classification_report(
            y_test,
            category_predictions,
            labels=category_model.classes_,
            zero_division=0,
        )
    )
    print("Category confusion matrix:")
    print(confusion_matrix(y_test, category_predictions, labels=category_model.classes_))

    ambiguity_predictions = ambiguity_model.predict(x_test)
    print("Ambiguity evaluation:")
    print(
        classification_report(
            amb_test,
            ambiguity_predictions,
            labels=[0, 1],
            zero_division=0,
        )
    )

    train_rows = data.loc[train_idx]
    metadata: dict[str, dict[str, str]] = {}
    for category in sorted(train_rows["issue_category"].unique()):
        category_rows = train_rows[train_rows["issue_category"] == category]
        skill_values = category_rows["required_skill"].unique()
        if len(skill_values) != 1:
            raise ValueError(f"Training split has inconsistent skills for {category}")

        # Conservative rule: choose the highest observed training priority.
        priority = max(
            category_rows["priority"].unique(),
            key=lambda value: PRIORITY_RANK[value],
        )
        metadata[category] = {
            "required_skill": str(skill_values[0]),
            "priority": str(priority),
        }

    artifact = {
        "format_version": FORMAT_VERSION,
        "model_version": f"internal-text-{dataset_hash[:12]}",
        "dataset_version": dataset_hash,
        "dataset_file": args.csv.name,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "category_model": category_model,
        "ambiguity_model": ambiguity_model,
        "classes": [str(value) for value in category_model.classes_],
        "metadata": metadata,
        "min_confidence": args.min_confidence,
        "ambiguity_threshold": args.ambiguity_threshold,
        "evaluation": {
            "category_accuracy": float(accuracy_score(y_test, category_predictions)),
            "category_macro_f1": float(
                f1_score(y_test, category_predictions, average="macro")
            ),
        },
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=args.output.parent,
            suffix=".joblib",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        joblib.dump(artifact, temporary_path)
        os.replace(temporary_path, args.output)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    print(
        json.dumps(
            {
                "artifact": str(args.output),
                "model_version": artifact["model_version"],
                "dataset_version": dataset_hash,
                "evaluation": artifact["evaluation"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()