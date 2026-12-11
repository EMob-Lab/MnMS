"""Apply validated review decisions to temporary input copies."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any

from script.preprocessing.preprocessing import (
    DuplicateJsonKeyError,
    QualityReport,
    _reject_duplicate_json_keys,
    _review_id,
)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"{value} is not a valid JSON value.")


def _parse_json_value(value: str) -> Any:
    return json.loads(value, parse_constant=_reject_json_constant)


def _pointer_parts(pointer: str) -> list[str]:
    if not pointer.startswith("/"):
        raise ValueError("JSON corrections require a non-empty JSON Pointer.")
    return [
        component.replace("~1", "/").replace("~0", "~")
        for component in pointer[1:].split("/")
    ]


def _set_json_pointer(payload: Any, pointer: str, value: Any) -> None:
    parts = _pointer_parts(pointer)
    parent = payload
    for component in parts[:-1]:
        if isinstance(parent, dict) and component in parent:
            parent = parent[component]
        elif isinstance(parent, list) and component.isdecimal() and int(component) < len(parent):
            parent = parent[int(component)]
        else:
            raise ValueError(f"JSON Pointer parent does not exist: {pointer}")

    last = parts[-1]
    if isinstance(parent, dict) and last in parent:
        if not _preserves_structure(parent[last], value):
            raise ValueError(f"Correction would remove existing JSON keys or array items: {pointer}")
        parent[last] = value
    elif isinstance(parent, dict):
        parent[last] = value
    elif isinstance(parent, list) and last.isdecimal() and int(last) < len(parent):
        index = int(last)
        if not _preserves_structure(parent[index], value):
            raise ValueError(f"Correction would remove existing JSON keys or array items: {pointer}")
        parent[index] = value
    else:
        raise ValueError(f"JSON Pointer target does not exist: {pointer}")


def _preserves_structure(previous: Any, corrected: Any) -> bool:
    if isinstance(previous, dict):
        return (
            isinstance(corrected, dict)
            and set(previous).issubset(corrected)
            and all(_preserves_structure(previous[key], corrected[key]) for key in previous)
        )
    if isinstance(previous, list):
        return (
            isinstance(corrected, list)
            and len(previous) == len(corrected)
            and all(_preserves_structure(old, new) for old, new in zip(previous, corrected))
        )
    return True


def _load_decisions(path: Path, report: QualityReport) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source, delimiter=";")
            headers = set(reader.fieldnames or [])
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as error:
        report.add(
            "review",
            "ERROR",
            "DECISIONS_FILE_READ_ERROR",
            f"Cannot read review decisions: {error}.",
            record_type="file",
        )
        return []

    required_headers = {
        "review_id",
        "target_path",
        "decision",
        "corrected_value",
        "reviewer",
        "validated_by",
        "rationale",
    }
    if not required_headers.issubset(headers):
        report.add(
            "review",
            "ERROR",
            "INVALID_DECISIONS_FILE",
            "The review decisions file is missing required columns.",
            record_type="file",
        )
        return []
    return rows


def apply_review_decisions(
    input_paths: dict[str, Path],
    working_paths: dict[str, Path],
    decisions_path: Path,
    initial_report: QualityReport,
) -> list[dict[str, str]]:
    """Apply only explicitly approved cell/JSON-value corrections to temp files."""
    for name, path in input_paths.items():
        if not path.is_file():
            initial_report.add(
                "review",
                "ERROR",
                "DECISIONS_INPUT_NOT_FOUND",
                f"Cannot apply corrections because the {name} input is missing: {path}.",
                record_type="file",
            )
            return []
    for name in input_paths:
        shutil.copyfile(input_paths[name], working_paths[name])

    decisions = _load_decisions(decisions_path, initial_report)
    issue_by_id = {_review_id(issue): issue for issue in initial_report.issues}
    seen_decisions: set[str] = set()
    csv_corrections: list[tuple[int, str, str, str]] = []
    json_corrections: dict[str, list[tuple[str, Any, str]]] = {
        "network": [],
        "odlayer": [],
    }
    applied_issues: list[dict[str, str]] = []

    for row_number, decision in enumerate(decisions, start=2):
        action = decision.get("decision", "").strip().upper()
        if not action:
            continue
        review_id = decision.get("review_id", "").strip()
        if review_id in seen_decisions:
            initial_report.add(
                "review",
                "ERROR",
                "DUPLICATE_REVIEW_DECISION",
                f"More than one decision was provided for review ID {review_id!r}.",
                record_type="decision",
                source_row=row_number,
            )
            continue
        seen_decisions.add(review_id)

        issue = issue_by_id.get(review_id)
        if issue is None:
            initial_report.add(
                "review",
                "ERROR",
                "UNKNOWN_REVIEW_ID",
                f"Review ID {review_id!r} does not match an issue in the current validation run.",
                record_type="decision",
                source_row=row_number,
            )
            continue
        if action != "CORRECT":
            initial_report.add(
                "review",
                "ERROR",
                "UNSUPPORTED_REVIEW_DECISION",
                f"Unsupported decision {action!r}; use CORRECT or leave the decision blank.",
                record_type="decision",
                record_id=review_id,
                source_row=row_number,
            )
            continue
        missing_validation = [
            field
            for field in ("corrected_value", "reviewer", "validated_by", "rationale")
            if not decision.get(field, "").strip()
        ]
        if missing_validation:
            initial_report.add(
                "review",
                "ERROR",
                "INCOMPLETE_REVIEW_DECISION",
                "A correction requires corrected_value, reviewer, validated_by, and rationale.",
                record_type="decision",
                record_id=review_id,
                source_row=row_number,
            )
            continue
        if issue["severity"] != "ERROR" or not issue["target_path"]:
            initial_report.add(
                "review",
                "ERROR",
                "UNCORRECTABLE_REVIEW_ISSUE",
                "This issue has no supported correction target; fix the source manually and rerun validation.",
                record_type="decision",
                record_id=review_id,
                source_row=row_number,
            )
            continue

        if issue["dataset"] == "demand":
            try:
                source_row = int(issue["source_row"])
            except ValueError:
                source_row = 0
            if source_row < 2:
                initial_report.add(
                    "review",
                    "ERROR",
                    "UNCORRECTABLE_REVIEW_ISSUE",
                    "Demand header or file-level issues cannot be corrected as a single cell.",
                    record_type="decision",
                    record_id=review_id,
                    source_row=row_number,
                )
                continue
            duplicate_target = next(
                (
                    correction
                    for correction in csv_corrections
                    if correction[:2] == (source_row, issue["target_path"])
                ),
                None,
            )
            if duplicate_target is not None:
                if duplicate_target[2] != decision["corrected_value"]:
                    initial_report.add(
                        "review",
                        "ERROR",
                        "CONFLICTING_REVIEW_CORRECTIONS",
                        "Multiple corrections target the same demand cell with different values.",
                        record_type="decision",
                        record_id=review_id,
                        source_row=row_number,
                        target_path=issue["target_path"],
                    )
                continue
            csv_corrections.append((source_row, issue["target_path"], decision["corrected_value"], review_id))
        elif issue["dataset"] in json_corrections:
            try:
                corrected_value = _parse_json_value(decision["corrected_value"])
            except (json.JSONDecodeError, ValueError) as error:
                initial_report.add(
                    "review",
                    "ERROR",
                    "INVALID_JSON_CORRECTION",
                    f"JSON corrected_value must be a valid JSON value: {error}.",
                    record_type="decision",
                    record_id=review_id,
                    source_row=row_number,
                )
                continue
            existing_correction = next(
                (
                    correction
                    for correction in json_corrections[issue["dataset"]]
                    if correction[0] == issue["target_path"]
                ),
                None,
            )
            if existing_correction is not None:
                if existing_correction[1] != corrected_value:
                    initial_report.add(
                        "review",
                        "ERROR",
                        "CONFLICTING_REVIEW_CORRECTIONS",
                        "Multiple corrections target the same JSON value with different values.",
                        record_type="decision",
                        record_id=review_id,
                        source_row=row_number,
                        target_path=issue["target_path"],
                    )
                continue
            json_corrections[issue["dataset"]].append((issue["target_path"], corrected_value, review_id))
        else:
            initial_report.add(
                "review",
                "ERROR",
                "UNCORRECTABLE_REVIEW_ISSUE",
                "This issue belongs to a dataset that cannot be corrected by this workflow.",
                record_type="decision",
                record_id=review_id,
                source_row=row_number,
            )

    if csv_corrections:
        try:
            with working_paths["demand"].open("r", encoding="utf-8-sig", newline="") as source:
                rows = list(csv.reader(source, delimiter=";", strict=True))
        except (OSError, UnicodeError, csv.Error) as error:
            initial_report.add(
                "review",
                "ERROR",
                "CSV_CORRECTION_SOURCE_ERROR",
                f"Cannot apply reviewed corrections to demand: {error}.",
                record_type="file",
            )
            rows = []
        header = rows[0] if rows else []
        for source_row, column, value, review_id in csv_corrections:
            if header.count(column) != 1 or source_row > len(rows):
                initial_report.add(
                    "review",
                    "ERROR",
                    "CORRECTION_TARGET_NOT_FOUND",
                    f"Demand correction target {column!r} on row {source_row} does not resolve uniquely.",
                    record_type="decision",
                    source_row=source_row,
                    target_path=column,
                )
                continue
            row = rows[source_row - 1]
            index = header.index(column)
            if index >= len(row):
                initial_report.add(
                    "review",
                    "ERROR",
                    "CORRECTION_TARGET_NOT_FOUND",
                    f"Demand row {source_row} has no cell for {column!r}.",
                    record_type="decision",
                    source_row=source_row,
                    target_path=column,
                )
                continue
            row[index] = value
            applied_issues.append(issue_by_id[review_id])
        if rows:
            with working_paths["demand"].open("w", encoding="utf-8", newline="") as destination:
                csv.writer(destination, delimiter=";", lineterminator="\n").writerows(rows)

    for dataset, corrections in json_corrections.items():
        if not corrections:
            continue
        try:
            with working_paths[dataset].open("r", encoding="utf-8") as source:
                payload = json.load(source, object_pairs_hook=_reject_duplicate_json_keys)
        except (OSError, json.JSONDecodeError, DuplicateJsonKeyError) as error:
            initial_report.add(
                "review",
                "ERROR",
                "JSON_CORRECTION_SOURCE_ERROR",
                f"Cannot apply reviewed corrections to {dataset}: {error}.",
                record_type="file",
            )
            continue
        for pointer, value, review_id in corrections:
            try:
                _set_json_pointer(payload, pointer, value)
                applied_issues.append(issue_by_id[review_id])
            except ValueError as error:
                initial_report.add(
                    "review",
                    "ERROR",
                    "CORRECTION_TARGET_NOT_FOUND",
                    str(error),
                    record_type="decision",
                    record_id=review_id,
                    target_path=pointer,
                )
        with working_paths[dataset].open("w", encoding="utf-8") as destination:
            json.dump(payload, destination, ensure_ascii=False, indent=2)
            destination.write("\n")

    return applied_issues
