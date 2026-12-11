"""Reusable, dataset-agnostic preprocessing functions for MnMS inputs.

This module contains parsing, validation, normalization, and report helpers.
Use ``preprocess_dataset.py`` as the command-line entry point.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from script.preprocessing.schemas import (
    DEMAND_COLUMNS,
    DEMAND_COLUMNS_BY_ROLE,
    DEMAND_COLUMN_ORDER,
    DEMAND_CONSTRAINTS,
    FORCED_PATH_COLUMNS,
    ODLAYER_PROPERTY_RULES,
    REQUIRED_DEMAND_COLUMNS,
    classify_demand_columns,
    classify_json_properties,
    json_schema_errors,
)

TIME_PATTERN = re.compile(r"^\d{2}:\d{2}:\d{2}(?:\.\d+)?$")
ISSUE_FIELDS = ("dataset", "record_type", "record_id", "source_row", "target_path", "severity", "code", "message")
REVIEW_LOG_FIELDS = (
    "review_id", "dataset", "record_type", "record_id", "source_row", "target_path",
    "severity", "code", "message", "review_guidance",
)
REVIEW_DECISION_FIELDS = (
    "review_id", "target_path", "decision", "corrected_value", "reviewer", "validated_by", "rationale",
)


class QualityReport:
    """Collect structured issues without altering or discarding source data."""

    def __init__(self) -> None:
        self.issues: list[dict[str, str]] = []

    def add(
        self,
        dataset: str,
        severity: str,
        code: str,
        message: str,
        *,
        record_type: str = "file",
        record_id: str = "",
        source_row: int | str = "",
        target_path: str = "",
    ) -> None:
        if severity == "ERROR" and target_path:
            self.issues = [
                issue
                for issue in self.issues
                if not (
                    issue["dataset"] == dataset
                    and issue["code"] == "SCHEMA_VALIDATION_ERROR"
                    and issue["target_path"] == target_path
                )
            ]
        self.issues.append({
            "dataset": dataset,
            "record_type": record_type,
            "record_id": str(record_id),
            "source_row": str(source_row),
            "target_path": target_path,
            "severity": severity,
            "code": code,
            "message": message,
        })

    def write_csv(self, destination: Path, dataset: str) -> None:
        with destination.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=ISSUE_FIELDS, delimiter=";")
            writer.writeheader()
            writer.writerows(issue for issue in self.issues if issue["dataset"] == dataset)

    def count(self, severity: str, dataset: str | None = None) -> int:
        return sum(
            issue["severity"] == severity and (dataset is None or issue["dataset"] == dataset)
            for issue in self.issues
        )


def review_guidance(issue: dict[str, str]) -> str:
    """Suggest a conservative human review; this never performs the action."""
    code = issue["code"]
    if code in {"MISSING_ORIGIN", "INVALID_ORIGIN", "MISSING_DESTINATION", "INVALID_DESTINATION", "INVALID_COORDINATE"}:
        return (
            "Check the format and CRS with the source. If a reliable value is available, record it only "
            "in a derived copy with provenance; otherwise propose excluding the row for validation."
        )
    if code in {"REPEATED_ID", "EXACT_DUPLICATE_ROW"}:
        return "Compare with the source and verify the meaning of the ID; retain by default and only propose exclusion after confirmation."
    if code == "DEPARTURES_NOT_SORTED":
        return "Check whether the order is expected; the source CSV remains unchanged and the simulation export can be sorted stably."
    if code == "IDENTICAL_ORIGIN_DESTINATION":
        return "Potentially valid case; retain unless domain requirements indicate otherwise."
    if code in {"UNKNOWN_UPSTREAM_NODE", "UNKNOWN_DOWNSTREAM_NODE", "UNKNOWN_STOP_SECTION", "UNKNOWN_LINE_STOP"}:
        return "Compare the identifiers with the reference source and the network; do not remap or remove records automatically."
    if code in {"ZERO_SECTION_LENGTH", "STOP_RELATIVE_POSITION_OUT_OF_RANGE", "INVALID_SECTION_LENGTH", "NEGATIVE_SECTION_LENGTH"}:
        return "Check the units, geometry, and source-format rules; retain until validated."
    if issue["severity"] == "INFO":
        return "Informational finding only; no correction is recommended."
    if issue["severity"] == "WARNING":
        return "Check the context; retain by default and document any proposed correction or exclusion."
    return (
        "Potential structural error: find the value in the authoritative source. "
        "Apply it only in a derived copy or propose exclusion after documented validation."
    )


def _review_id(issue: dict[str, str]) -> str:
    identity = "|".join(issue[field] for field in (
        "dataset", "record_type", "record_id", "source_row", "target_path", "code", "message",
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def write_review_logs(report: QualityReport, output_dir: Path) -> None:
    """Write issue explanations and a blank human-validation decision template."""
    with (output_dir / "review_log.csv").open("w", encoding="utf-8", newline="") as log_file:
        writer = csv.DictWriter(log_file, fieldnames=REVIEW_LOG_FIELDS, delimiter=";")
        writer.writeheader()
        for issue in report.issues:
            writer.writerow({"review_id": _review_id(issue), **issue, "review_guidance": review_guidance(issue)})

    with (output_dir / "review_decisions_template.csv").open("w", encoding="utf-8", newline="") as decisions_file:
        writer = csv.DictWriter(decisions_file, fieldnames=REVIEW_DECISION_FIELDS, delimiter=";")
        writer.writeheader()
        for issue in report.issues:
            writer.writerow({
                "review_id": _review_id(issue),
                "target_path": issue["target_path"],
                "decision": "",
                "corrected_value": "",
                "reviewer": "",
                "validated_by": "",
                "rationale": "",
            })


def parse_coordinate(value: str) -> tuple[Decimal, Decimal] | None:
    """Parse the MnMS ``x y`` coordinate format, accepting any whitespace."""
    parts = value.split()
    if len(parts) != 2:
        return None
    try:
        x, y = (Decimal(part) for part in parts)
    except InvalidOperation:
        return None
    if not x.is_finite() or not y.is_finite():
        return None
    return x, y


def format_coordinate(point: tuple[Decimal, Decimal]) -> str:
    """Return a whitespace-normalized coordinate without float conversion."""
    return " ".join(format(value.normalize(), "f") for value in point)


def parse_departure(value: str) -> tuple[time, float] | None:
    """Parse HH:MM:SS[.fraction] strictly, for validation and stable sorting."""
    if not TIME_PATTERN.fullmatch(value):
        return None
    try:
        parsed = time.fromisoformat(value)
    except ValueError:
        return None
    seconds = parsed.hour * 3600 + parsed.minute * 60 + parsed.second + parsed.microsecond / 1_000_000
    return parsed, seconds


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _field_indexes(header: list[str], report: QualityReport) -> dict[str, int]:
    duplicates = [name for name, count in Counter(header).items() if count > 1]
    if duplicates:
        report.add(
            "demand", "ERROR", "DUPLICATE_COLUMN_NAMES",
            f"Repeated headers create ambiguous field names: {', '.join(duplicates)}. No column will be rewritten.",
        )

    indexes: dict[str, int] = {}
    for position, name in enumerate(header):
        if name not in indexes:
            indexes[name] = position

    for name in REQUIRED_DEMAND_COLUMNS:
        if name not in header:
            report.add("demand", "ERROR", "MISSING_REQUIRED_COLUMN", f"Missing required column: {name}.", target_path=name)
        elif header.count(name) == 1:
            indexes[name] = header.index(name)

    present_mandatory = [name for name in header if name in REQUIRED_DEMAND_COLUMNS]
    if all(name in header for name in REQUIRED_DEMAND_COLUMNS) and present_mandatory != list(REQUIRED_DEMAND_COLUMNS):
        report.add(
            "demand",
            "WARNING",
            "MANDATORY_COLUMN_ORDER",
            "Mandatory demand columns are not in the declared order "
            + ", ".join(REQUIRED_DEMAND_COLUMNS)
            + "; source columns are retained and no columns are reordered during validation.",
        )

    classification = classify_demand_columns(header)
    for name in classification["unknown"]:
        report.add(
            "demand",
            "WARNING",
            "UNKNOWN_OPTIONAL_COLUMN",
            f"Unknown property '{name}'. MnMS does not recognize this property, so it is ignored by the current implementation and should be reviewed for future integration.",
            record_type="column",
            record_id=name,
        )

    for name in classification["deprecated"]:
        report.add(
            "demand",
            "WARNING",
            "DEPRECATED_OPTIONAL_COLUMN",
            f"Deprecated optional column '{name}' is present. MnMS does not use it for forced paths; use "
            + ", ".join(FORCED_PATH_COLUMNS)
            + " instead.",
            record_type="column",
            record_id=name,
        )

    for constraint in DEMAND_CONSTRAINTS:
        if constraint["type"] != "all_or_none":
            continue
        columns = constraint["columns"]
        present = [name for name in columns if name in header]
        if present and len(present) != len(columns):
            report.add(
                "demand",
                "ERROR",
                constraint["issueCode"],
                f"{constraint['message']} Columns: {', '.join(columns)}.",
                record_type="header",
                target_path=",".join(columns),
            )

    return indexes


def _demand_issue_code(prefix: str, column: str) -> str:
    return prefix + "_" + re.sub(r"[^A-Z0-9]+", "_", column.upper()).strip("_")


def preprocess_demand(
    source: Path,
    output_dir: Path,
    report: QualityReport,
    *,
    write_normalized: bool = True,
) -> dict[str, Any]:
    """Validate and normalize demand while retaining every parsed CSV row."""
    with source.open("r", encoding="utf-8-sig", newline="") as input_file:
        rows = list(csv.reader(input_file, delimiter=";", strict=True))
    if not rows:
        report.add("demand", "ERROR", "EMPTY_FILE", "The demand file is empty.")
        if write_normalized:
            (output_dir / "demand_normalized.csv").write_text("", encoding="utf-8")
        return {"data_rows": 0, "header": [], "rows": [], "blocking_rows": 0}

    header = rows[0]
    indexes = _field_indexes(header, report)
    if not header:
        report.add("demand", "ERROR", "EMPTY_HEADER", "The header row is empty.")

    seen_ids: dict[str, list[int]] = defaultdict(list)
    seen_rows: dict[tuple[str, ...], list[int]] = defaultdict(list)
    parsed_departures: list[tuple[int, float]] = []
    records: list[dict[str, Any]] = []
    blocking_rows = 0

    for source_row, original in enumerate(rows[1:], start=2):
        fields = list(original)
        original_fields = list(original)
        row_issue_start = len(report.issues)
        if not fields:
            report.add("demand", "ERROR", "EMPTY_ROW", "Blank row retained in the normalized copy.", source_row=source_row)
            records.append({
                "row": fields,
                "original_row": original_fields,
                "source_row": source_row,
                "departure_seconds": None,
            })
            blocking_rows += 1
            continue
        if len(fields) != len(header):
            report.add(
                "demand", "ERROR", "COLUMN_COUNT_MISMATCH",
                f"{len(fields)} values for {len(header)} columns; the row is retained unchanged.",
                source_row=source_row,
            )

        required_values: dict[str, str] = {}
        for column in REQUIRED_DEMAND_COLUMNS:
            index = indexes.get(column)
            if index is not None and index < len(fields):
                required_values[column] = fields[index].strip()
                fields[index] = required_values[column]
        record_id = next(
            (
                required_values[column]
                for column in REQUIRED_DEMAND_COLUMNS
                if DEMAND_COLUMNS[column].role == "identifier"
            ),
            "",
        )
        departure_seconds: float | None = None
        parsed_points: dict[str, tuple[Decimal, Decimal]] = {}
        for column in REQUIRED_DEMAND_COLUMNS:
            if column not in required_values:
                continue
            value = required_values[column]
            validation = DEMAND_COLUMNS[column].validation

            if validation == "identifier":
                if not value:
                    report.add(
                        "demand", "ERROR", _demand_issue_code("MISSING", column),
                        f"Required identifier {column} is empty.",
                        record_id=record_id, source_row=source_row, target_path=column,
                    )
                elif DEMAND_COLUMNS[column].role == "identifier":
                    seen_ids[value].append(source_row)
            elif validation == "departure_time":
                parsed = parse_departure(value)
                if not value:
                    report.add("demand", "ERROR", _demand_issue_code("MISSING", column), f"Required time {column} is empty.", record_id=record_id, source_row=source_row, target_path=column)
                elif parsed is None:
                    report.add("demand", "ERROR", _demand_issue_code("INVALID", column), f"Unreadable or invalid time in {column}: {value!r}.", record_id=record_id, source_row=source_row, target_path=column)
                else:
                    departure_seconds = parsed[1]
                    parsed_departures.append((source_row, departure_seconds))
            elif validation == "coordinate":
                point = parse_coordinate(value)
                if not value:
                    report.add("demand", "ERROR", _demand_issue_code("MISSING", column), f"Missing {column} coordinate.", record_id=record_id, source_row=source_row, target_path=column)
                elif point is None:
                    report.add(
                        "demand", "ERROR", _demand_issue_code("INVALID", column),
                        f"The {column} coordinate cannot be parsed as two finite numbers: {value!r}.",
                        record_id=record_id, source_row=source_row, target_path=column,
                    )
                else:
                    parsed_points[column] = point
                    fields[indexes[column]] = format_coordinate(point)
            elif not value:
                report.add(
                    "demand",
                    "ERROR",
                    _demand_issue_code("MISSING", column),
                    f"Required value for {column} is empty.",
                    record_id=record_id,
                    source_row=source_row,
                    target_path=column,
                )

        _validate_declared_demand_row(header, indexes, fields, source_row, record_id, report)

        origin_column = DEMAND_COLUMNS_BY_ROLE["origin"]
        destination_column = DEMAND_COLUMNS_BY_ROLE["destination"]
        if (
            origin_column in parsed_points
            and destination_column in parsed_points
            and parsed_points[origin_column] == parsed_points[destination_column]
        ):
            report.add(
                "demand", "INFO", "IDENTICAL_ORIGIN_DESTINATION",
                "Origin and destination are identical; retained for domain review.",
                record_id=record_id, source_row=source_row,
            )

        row_key = tuple(original)
        seen_rows[row_key].append(source_row)
        if len(report.issues) > row_issue_start and any(
            issue["severity"] == "ERROR" and issue["source_row"] == str(source_row)
            for issue in report.issues[row_issue_start:]
        ):
            blocking_rows += 1
        records.append({
            "row": fields,
            "original_row": original_fields,
            "source_row": source_row,
            "departure_seconds": departure_seconds,
        })

    for record_id, source_rows in seen_ids.items():
        if len(source_rows) > 1:
            for source_row in source_rows:
                report.add(
                    "demand", "WARNING", "REPEATED_ID",
                    f"Identifier present in rows {', '.join(map(str, source_rows))}; no occurrence was removed.",
                    record_id=record_id, source_row=source_row,
                )
    for source_rows in seen_rows.values():
        if len(source_rows) > 1:
            for source_row in source_rows:
                report.add(
                    "demand", "WARNING", "EXACT_DUPLICATE_ROW",
                    f"Row repeated exactly in rows {', '.join(map(str, source_rows))}; retained.",
                    source_row=source_row,
                )
    for previous, current in zip(parsed_departures, parsed_departures[1:]):
        if current[1] < previous[1]:
            report.add(
                "demand", "WARNING", "DEPARTURES_NOT_SORTED",
                f"Departure in row {current[0]} is earlier than the preceding parsable departure in row {previous[0]}; no row was removed.",
                source_row=current[0],
            )

    if write_normalized:
        with (output_dir / "demand_normalized.csv").open("w", encoding="utf-8", newline="") as output_file:
            writer = csv.writer(output_file, delimiter=";", lineterminator="\n")
            writer.writerows(rows[:1])
            writer.writerows(record["row"] for record in records)

    if records and any(
        issue["dataset"] == "demand" and issue["severity"] == "ERROR" and not issue["source_row"]
        for issue in report.issues
    ):
        blocking_rows = len(records)
    return {"data_rows": len(records), "header": header, "rows": records, "blocking_rows": blocking_rows}


def write_derived_demand(destination: Path, demand_result: dict[str, Any]) -> None:
    """Write demand with schema-known columns first and stable departure ordering."""
    header = demand_result["header"]
    known_columns = [name for name in DEMAND_COLUMN_ORDER if name in header]
    unknown_columns = [name for name in header if name not in DEMAND_COLUMN_ORDER]
    ordered_header = [*known_columns, *unknown_columns]
    column_indexes = [header.index(name) for name in ordered_header]

    indexed_records = list(enumerate(demand_result["rows"]))
    indexed_records.sort(key=lambda item: (item[1]["departure_seconds"], item[0]))
    with destination.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.writer(output_file, delimiter=";", lineterminator="\n")
        writer.writerow(ordered_header)
        for _, record in indexed_records:
            original_row = record["original_row"]
            writer.writerow([original_row[index] for index in column_indexes])


def _finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _position_is_valid(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(_finite_number(v) for v in value)


def _network_issue(
    report: QualityReport,
    code: str,
    message: str,
    *,
    severity: str = "ERROR",
    record_type: str = "record",
    record_id: str = "",
    target_path: str = "",
) -> None:
    report.add(
        "network",
        severity,
        code,
        message,
        record_type=record_type,
        record_id=record_id,
        target_path=target_path,
    )


def _json_pointer(*components: object) -> str:
    return "/" + "/".join(
        str(component).replace("~", "~0").replace("/", "~1")
        for component in components
    )


def _report_json_schema_issues(report: QualityReport, dataset: str, payload: Any) -> None:
    """Report structural/type violations declared by the dataset JSON schema."""
    for error in json_schema_errors(payload, dataset):
        path = [str(component) for component in error.absolute_path]
        if error.validator == "required" and isinstance(error.instance, dict):
            missing = [
                name
                for name in error.validator_value
                if name not in error.instance
            ]
            for name in missing:
                error_path = ".".join([*path, name])
                pointer = "/" + "/".join(
                    component.replace("~", "~0").replace("/", "~1")
                    for component in [*path, name]
                )
                report.add(
                    dataset,
                    "ERROR",
                    "SCHEMA_VALIDATION_ERROR",
                    f"JSON Schema violation at {error_path}: required property '{name}' is missing.",
                    record_type="schema",
                    record_id=error_path,
                    target_path=pointer,
                )
            continue

        location = ".".join(path) or "$"
        pointer = "/" + "/".join(
            component.replace("~", "~0").replace("/", "~1")
            for component in path
        ) if path else ""
        report.add(
            dataset,
            "ERROR",
            "SCHEMA_VALIDATION_ERROR",
            f"JSON Schema violation at {location}: {error.message}",
            record_type="schema",
            record_id=location,
            target_path=pointer,
        )


def validate_network(source: Path, report: QualityReport) -> dict[str, int]:
    """Check structural network references; do not edit or deduplicate the network."""
    try:
        with source.open("r", encoding="utf-8") as input_file:
            network = json.load(input_file, object_pairs_hook=_reject_duplicate_json_keys)
    except DuplicateJsonKeyError as error:
        _network_issue(report, "DUPLICATE_JSON_KEY", f"Duplicate JSON key '{error.args[0]}'.", record_type="file")
        return {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        _network_issue(report, "UNREADABLE_JSON", f"Cannot read the JSON file: {error}.", record_type="file")
        return {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}
    _report_json_schema_issues(report, "network", network)
    if not isinstance(network, dict):
        _network_issue(report, "INVALID_ROOT", "The network JSON root must be an object.", record_type="file")
        return {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}

    root_fields = classify_json_properties(network, "ROOT")
    for name in root_fields["unknown"]:
        _network_issue(
            report,
            "UNKNOWN_NETWORK_PROPERTY",
            f"Unknown network property '{name}' is ignored by the current schema; verify it before future integration.",
            severity="WARNING",
            record_type="root_property",
            record_id=name,
        )

    roads = network.get("ROADS")
    if not isinstance(roads, dict):
        _network_issue(report, "MISSING_ROADS", "The ROADS block is missing or invalid.", record_type="file", target_path="/ROADS")
        return {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}

    roads_fields = classify_json_properties(roads, "ROADS")
    for name in roads_fields["unknown"]:
        _network_issue(
            report,
            "UNKNOWN_ROADS_PROPERTY",
            f"Unknown ROADS property '{name}' is ignored by the current schema; verify it before future integration.",
            severity="WARNING",
            record_type="roads_property",
            record_id=name,
        )

    nodes, sections, stops = roads.get("NODES"), roads.get("SECTIONS"), roads.get("STOPS")
    zones = roads.get("ZONES")
    for name, value in (("NODES", nodes), ("SECTIONS", sections), ("STOPS", stops), ("ZONES", zones)):
        if not isinstance(value, dict):
            _network_issue(report, f"INVALID_{name}", f"ROADS.{name} is missing or is not an object.", record_type="file", target_path=_json_pointer("ROADS", name))
    if not all(isinstance(value, dict) for value in (nodes, sections, stops, zones)):
        return {
            "nodes": len(nodes) if isinstance(nodes, dict) else 0,
            "sections": len(sections) if isinstance(sections, dict) else 0,
            "stops": len(stops) if isinstance(stops, dict) else 0,
            "layers": len(network.get("LAYERS", [])) if isinstance(network.get("LAYERS"), list) else 0,
        }

    node_ids: set[str] = set()
    for key, node in nodes.items():
        if not isinstance(node, dict):
            _network_issue(report, "INVALID_NODE", "The node is not a JSON object.", record_id=key)
            continue
        node_fields = classify_json_properties(node, "NODE")
        for name in node_fields["unknown"]:
            _network_issue(report, "UNKNOWN_NODE_PROPERTY", f"Unknown node property '{name}'.", severity="WARNING", record_type="node", record_id=key)
        node_id = str(node.get("id", key))
        node_ids.add(node_id)
        if not _position_is_valid(node.get("position")):
            _network_issue(report, "INVALID_NODE_POSITION", "Position is missing or does not contain two finite numbers.", record_id=node_id, target_path=_json_pointer("ROADS", "NODES", key, "position"))

    section_ids = set(map(str, sections.keys()))
    for key, section in sections.items():
        if not isinstance(section, dict):
            _network_issue(report, "INVALID_SECTION", "The section is not a JSON object.", record_id=key)
            continue
        section_fields = classify_json_properties(section, "SECTION")
        for name in section_fields["unknown"]:
            _network_issue(report, "UNKNOWN_SECTION_PROPERTY", f"Unknown section property '{name}'.", severity="WARNING", record_type="section", record_id=key)

        section_id = str(section.get("id", key))
        upstream = section.get("upstream")
        downstream = section.get("downstream")
        if upstream is None or downstream is None:
            _network_issue(report, "MISSING_SECTION_ENDPOINT", "Upstream or downstream endpoint is missing.", record_id=section_id, target_path=_json_pointer("ROADS", "SECTIONS", key))
        else:
            if str(upstream) not in node_ids:
                _network_issue(report, "UNKNOWN_UPSTREAM_NODE", f"Upstream node {upstream!r} was not found.", record_id=section_id, target_path=_json_pointer("ROADS", "SECTIONS", key, "upstream"))
            if str(downstream) not in node_ids:
                _network_issue(report, "UNKNOWN_DOWNSTREAM_NODE", f"Downstream node {downstream!r} was not found.", record_id=section_id, target_path=_json_pointer("ROADS", "SECTIONS", key, "downstream"))

        length = section.get("length")
        if length is None or not _finite_number(length):
            _network_issue(report, "INVALID_SECTION_LENGTH", "Length is missing or not finite.", record_id=section_id, target_path=_json_pointer("ROADS", "SECTIONS", key, "length"))
        elif float(length) < 0:
            _network_issue(report, "NEGATIVE_SECTION_LENGTH", f"Negative length: {length}.", record_id=section_id, target_path=_json_pointer("ROADS", "SECTIONS", key, "length"))
        elif float(length) == 0:
            _network_issue(report, "ZERO_SECTION_LENGTH", "Zero length requires review; retained because it may represent a connector.", severity="WARNING", record_id=section_id)

    for key, stop in stops.items():
        if not isinstance(stop, dict):
            _network_issue(report, "INVALID_STOP", "The stop is not a JSON object.", record_id=key)
            continue
        stop_fields = classify_json_properties(stop, "STOP")
        for name in stop_fields["unknown"]:
            _network_issue(report, "UNKNOWN_STOP_PROPERTY", f"Unknown stop property '{name}'.", severity="WARNING", record_type="stop", record_id=key)

        stop_id = str(stop.get("id", key))
        section_id = stop.get("section")
        if section_id is not None and str(section_id) not in section_ids:
            _network_issue(report, "UNKNOWN_STOP_SECTION", f"Reference section {section_id!r} was not found.", record_id=stop_id, target_path=_json_pointer("ROADS", "STOPS", key, "section"))
        if "absolute_position" in stop and not _position_is_valid(stop["absolute_position"]):
            _network_issue(report, "INVALID_STOP_POSITION", "Absolute position is missing or does not contain two finite numbers.", record_id=stop_id, target_path=_json_pointer("ROADS", "STOPS", key, "absolute_position"))
        relative_position = stop.get("relative_position")
        if relative_position is not None and not _finite_number(relative_position):
            _network_issue(report, "INVALID_STOP_RELATIVE_POSITION", "Relative position is not finite.", record_id=stop_id, target_path=_json_pointer("ROADS", "STOPS", key, "relative_position"))
        elif relative_position is not None and not 0 <= float(relative_position) <= 1:
            _network_issue(report, "STOP_RELATIVE_POSITION_OUT_OF_RANGE", f"Relative position {relative_position} is outside [0, 1]; review required, with no automatic removal.", severity="WARNING", record_id=stop_id)

    for key, zone in zones.items():
        if not isinstance(zone, dict):
            _network_issue(report, "INVALID_ZONE", "The zone is not a JSON object.", record_id=key)
            continue

        zone_fields = classify_json_properties(zone, "ZONE")
        for name in zone_fields["unknown"]:
            _network_issue(report, "UNKNOWN_ZONE_PROPERTY", f"Unknown zone property '{name}'.", severity="WARNING", record_type="zone", record_id=key)

        if not _is_text(zone.get("id", key)):
            _network_issue(report, "INVALID_ZONE_ID", "Zone id is missing or is not text.", record_id=key, target_path=_json_pointer("ROADS", "ZONES", key, "id"))

        zone_sections = zone.get("sections")
        if zone_sections is not None:
            if not _is_string_list(zone_sections):
                _network_issue(report, "INVALID_ZONE_SECTIONS", "Zone sections must be an array of section identifiers.", record_id=key, target_path=_json_pointer("ROADS", "ZONES", key, "sections"))
            elif any(str(section_id) not in section_ids for section_id in zone_sections):
                _network_issue(report, "UNKNOWN_ZONE_SECTION", f"Zone '{key}' references a section that does not exist.", record_id=key, target_path=_json_pointer("ROADS", "ZONES", key, "sections"))

    layers = network.get("LAYERS", [])
    if not isinstance(layers, list):
        _network_issue(report, "INVALID_LAYERS", "LAYERS must be a list.", record_type="file")
        layers = []

    for layer_index, layer in enumerate(layers):
        if not isinstance(layer, dict):
            _network_issue(report, "INVALID_LAYER", "The layer is not a JSON object.", record_type="layer")
            continue
        layer_fields = classify_json_properties(layer, "LAYER")
        for name in layer_fields["unknown"]:
            _network_issue(report, "UNKNOWN_LAYER_PROPERTY", f"Unknown layer property '{name}'.", severity="WARNING", record_type="layer", record_id=str(layer.get("ID", "")))

        if not _is_text(layer.get("ID")):
            _network_issue(report, "INVALID_LAYER_ID", "Layer ID is missing or is not text.", record_type="layer", target_path=_json_pointer("LAYERS", layer_index, "ID"))
        if not _is_text(layer.get("TYPE")):
            _network_issue(report, "INVALID_LAYER_TYPE", "Layer TYPE is missing or is not text.", record_type="layer", target_path=_json_pointer("LAYERS", layer_index, "TYPE"))
        if not _is_text(layer.get("VEH_TYPE")):
            _network_issue(report, "INVALID_LAYER_VEH_TYPE", "Layer VEH_TYPE is missing or is not text.", record_type="layer", target_path=_json_pointer("LAYERS", layer_index, "VEH_TYPE"))
        if not _is_positive_number(layer.get("DEFAULT_SPEED")):
            _network_issue(report, "INVALID_LAYER_DEFAULT_SPEED", "Layer DEFAULT_SPEED must be a positive finite number.", record_type="layer", target_path=_json_pointer("LAYERS", layer_index, "DEFAULT_SPEED"))
        if not isinstance(layer.get("SERVICES"), list):
            _network_issue(report, "INVALID_LAYER_SERVICES", "Layer SERVICES must be an array.", record_type="layer", target_path=_json_pointer("LAYERS", layer_index, "SERVICES"))

        for line_index, line in enumerate(layer.get("LINES", []) or []):
            if not isinstance(line, dict):
                _network_issue(report, "INVALID_TRANSIT_LINE", "The transit line is not a JSON object.", record_type="line")
                continue
            line_fields = classify_json_properties(line, "LINE")
            for name in line_fields["unknown"]:
                _network_issue(report, "UNKNOWN_LINE_PROPERTY", f"Unknown line property '{name}'.", severity="WARNING", record_type="line", record_id=str(line.get("ID", "")))

            line_id = str(line.get("ID", ""))
            if not _is_text(line_id):
                _network_issue(report, "INVALID_LINE_ID", "Transit-line ID is missing or is not text.", record_type="line", target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "ID"))
            stops_in_line = line.get("STOPS")
            sections_in_line = line.get("SECTIONS")
            timetable = line.get("TIMETABLE")
            bidirectional = line.get("BIDIRECTIONAL")

            if not _is_string_list(stops_in_line):
                _network_issue(report, "INVALID_LINE_STOPS", "Transit-line STOPS must be an array of stop IDs.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "STOPS"))
            if not _is_nested_string_lists(sections_in_line):
                _network_issue(report, "INVALID_LINE_SECTIONS", "Transit-line SECTIONS must be an array of arrays of section IDs.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "SECTIONS"))
            if not isinstance(timetable, list):
                _network_issue(report, "INVALID_LINE_TIMETABLE", "Transit-line TIMETABLE must be an array.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "TIMETABLE"))
            elif not all(parse_departure(str(departure)) is not None for departure in timetable):
                _network_issue(report, "INVALID_LINE_TIMETABLE_VALUE", "Transit-line TIMETABLE contains an invalid departure time.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "TIMETABLE"))
            if not isinstance(bidirectional, bool):
                _network_issue(report, "INVALID_LINE_BIDIRECTIONAL", "Transit-line BIDIRECTIONAL must be a boolean.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "BIDIRECTIONAL"))

            if _is_string_list(stops_in_line) and _is_nested_string_lists(sections_in_line):
                if len(stops_in_line) != len(sections_in_line) + 1:
                    _network_issue(report, "INCONSISTENT_LINE_STOPS_SECTIONS", "The number of line stops must equal the number of section groups plus one.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index))

            if _is_string_list(stops_in_line):
                for stop_index, stop_id in enumerate(stops_in_line):
                    if stop_id not in stops:
                        _network_issue(report, "UNKNOWN_LINE_STOP", f"Stop {stop_id!r} used by line {line_id!r} is absent from ROADS.STOPS.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "STOPS", stop_index))
            if _is_nested_string_lists(sections_in_line):
                for group_index, section_group in enumerate(sections_in_line):
                    for section_index, section_id in enumerate(section_group):
                        if section_id not in section_ids:
                            _network_issue(report, "UNKNOWN_LINE_SECTION", f"Section {section_id!r} used by line {line_id!r} is absent from ROADS.SECTIONS.", record_type="line", record_id=line_id, target_path=_json_pointer("LAYERS", layer_index, "LINES", line_index, "SECTIONS", group_index, section_index))

    transit_links = network.get("TRANSIT", [])
    if not isinstance(transit_links, list):
        _network_issue(report, "INVALID_TRANSIT_LINKS", "TRANSIT must be an array.", record_type="file")
    else:
        seen_transit_ids: set[str] = set()
        for transit_index, transit_link in enumerate(transit_links):
            if not isinstance(transit_link, dict):
                _network_issue(report, "INVALID_TRANSIT_LINK", "A TRANSIT entry is not a JSON object.", record_type="transit_link")
                continue
            transit_fields = classify_json_properties(transit_link, "TRANSIT_LINK")
            for name in transit_fields["unknown"]:
                _network_issue(report, "UNKNOWN_TRANSIT_PROPERTY", f"Unknown transit-link property '{name}'.", severity="WARNING", record_type="transit_link")

            transit_id = transit_link.get("ID")
            if not _is_text(transit_id):
                _network_issue(report, "INVALID_TRANSIT_LINK_ID", "Transit-link ID is missing or is not text.", record_type="transit_link", target_path=_json_pointer("TRANSIT", transit_index, "ID"))
            elif transit_id in seen_transit_ids:
                _network_issue(report, "DUPLICATE_TRANSIT_LINK_ID", f"Duplicate transit-link ID '{transit_id}'.", record_type="transit_link", record_id=transit_id)
            else:
                seen_transit_ids.add(transit_id)

            if not _is_text(transit_link.get("UPSTREAM")):
                _network_issue(report, "INVALID_TRANSIT_UPSTREAM", "Transit-link UPSTREAM is missing or is not text.", record_type="transit_link", target_path=_json_pointer("TRANSIT", transit_index, "UPSTREAM"))
            if not _is_text(transit_link.get("DOWNSTREAM")):
                _network_issue(report, "INVALID_TRANSIT_DOWNSTREAM", "Transit-link DOWNSTREAM is missing or is not text.", record_type="transit_link", target_path=_json_pointer("TRANSIT", transit_index, "DOWNSTREAM"))
            if not _is_finite_number(transit_link.get("LENGTH")) or float(transit_link.get("LENGTH", 0)) < 0:
                _network_issue(report, "INVALID_TRANSIT_LENGTH", "Transit-link LENGTH must be a finite non-negative number.", record_type="transit_link", target_path=_json_pointer("TRANSIT", transit_index, "LENGTH"))
            if not isinstance(transit_link.get("COSTS"), dict):
                _network_issue(report, "INVALID_TRANSIT_COSTS", "Transit-link COSTS must be an object.", record_type="transit_link", target_path=_json_pointer("TRANSIT", transit_index, "COSTS"))

    return {"nodes": len(nodes), "sections": len(sections), "stops": len(stops), "layers": len(layers)}


class DuplicateJsonKeyError(ValueError):
    """Raised when a JSON object contains a duplicate reserved or user key."""


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError(key)
        result[key] = value
    return result


def validate_cross_file_consistency(
    demand_path: Path,
    network_path: Path,
    odlayer_path: Path,
    report: QualityReport,
) -> None:
    """Compare demand, network, and OD identifiers/coordinates without editing files."""
    if not demand_path.is_file() or not network_path.is_file() or not odlayer_path.is_file():
        return

    try:
        with network_path.open("r", encoding="utf-8") as source:
            network = json.load(source)
        with odlayer_path.open("r", encoding="utf-8") as source:
            odlayer = json.load(source)
        with demand_path.open("r", encoding="utf-8-sig", newline="") as source:
            rows = list(csv.reader(source, delimiter=";", strict=True))
    except (OSError, json.JSONDecodeError, csv.Error, UnicodeError):
        return

    if not rows:
        return

    header = rows[0]
    origin_column = DEMAND_COLUMNS_BY_ROLE["origin"]
    destination_column = DEMAND_COLUMNS_BY_ROLE["destination"]
    identifier_column = DEMAND_COLUMNS_BY_ROLE["identifier"]
    try:
        origin_index = header.index(origin_column)
        destination_index = header.index(destination_column)
        id_index = header.index(identifier_column)
    except ValueError:
        return

    roads = network.get("ROADS") if isinstance(network, dict) else None
    nodes = roads.get("NODES") if isinstance(roads, dict) else None
    node_ids = set(nodes.keys()) if isinstance(nodes, dict) else set()

    od_origins = odlayer.get("ORIGINS") if isinstance(odlayer, dict) else None
    od_destinations = odlayer.get("DESTINATIONS") if isinstance(odlayer, dict) else None
    od_ids = set(od_origins.keys()) if isinstance(od_origins, dict) else set()
    od_ids.update(od_destinations.keys() if isinstance(od_destinations, dict) else set())

    network_positions: list[tuple[float, float]] = []
    if isinstance(nodes, dict):
        for node in nodes.values():
            if isinstance(node, dict) and _position_is_valid(node.get("position")):
                position = node["position"]
                network_positions.append((float(position[0]), float(position[1])))

    out_of_bounds_count = 0

    first_coordinate_mode: bool | None = None
    for source_row, row in enumerate(rows[1:], start=2):
        if origin_index >= len(row) or destination_index >= len(row):
            continue
        record_id = row[id_index].strip() if id_index < len(row) else str(source_row)
        origin_text = row[origin_index].strip()
        destination_text = row[destination_index].strip()

        origin_point = parse_coordinate(origin_text)
        destination_point = parse_coordinate(destination_text)
        if origin_point is not None or destination_point is not None:
            if first_coordinate_mode is None:
                first_coordinate_mode = True
            elif first_coordinate_mode is False:
                report.add("demand", "WARNING", "MIXED_ORIGIN_DESTINATION_FORMAT", "The demand mixes node IDs and coordinates.", record_id=record_id, source_row=source_row)

            if network_positions:
                xs = [point[0] for point in network_positions]
                ys = [point[1] for point in network_positions]
                if origin_point is not None:
                    if not (min(xs) <= float(origin_point[0]) <= max(xs) and min(ys) <= float(origin_point[1]) <= max(ys)):
                        out_of_bounds_count += 1
                if destination_point is not None:
                    if not (min(xs) <= float(destination_point[0]) <= max(xs) and min(ys) <= float(destination_point[1]) <= max(ys)):
                        out_of_bounds_count += 1
        else:
            if first_coordinate_mode is None:
                first_coordinate_mode = False
            elif first_coordinate_mode is True:
                report.add("demand", "WARNING", "MIXED_ORIGIN_DESTINATION_FORMAT", "The demand mixes coordinates and node IDs.", record_id=record_id, source_row=source_row)

            if origin_text and origin_text not in node_ids and origin_text not in od_ids:
                report.add(
                    "demand", "ERROR", "UNKNOWN_ORIGIN_REFERENCE",
                    f"Unknown origin node/OD ID: {origin_text}.",
                    record_type="cross_file",
                    record_id=record_id,
                    source_row=source_row,
                    target_path=origin_column,
                )
            if destination_text and destination_text not in node_ids and destination_text not in od_ids:
                report.add(
                    "demand", "ERROR", "UNKNOWN_DESTINATION_REFERENCE",
                    f"Unknown destination node/OD ID: {destination_text}.",
                    record_type="cross_file",
                    record_id=record_id,
                    source_row=source_row,
                    target_path=destination_column,
                )
    if out_of_bounds_count:
        report.add("demand", "WARNING", "DEMAND_COORDINATE_OUT_OF_NETWORK_BOUNDS", f"{out_of_bounds_count} origin/destination coordinates fall outside the network node bounds.", record_type="cross_file")


def validate_odlayer(source: Path, report: QualityReport) -> dict[str, int]:
    """Check origin/destination coordinate syntax without snapping or filtering."""
    try:
        with source.open("r", encoding="utf-8") as input_file:
            odlayer = json.load(input_file, object_pairs_hook=_reject_duplicate_json_keys)
    except DuplicateJsonKeyError as error:
        report.add("odlayer", "ERROR", "DUPLICATE_JSON_KEY", f"Duplicate JSON key '{error.args[0]}'.", record_type="file")
        return {"origins": 0, "destinations": 0}
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        report.add("odlayer", "ERROR", "UNREADABLE_JSON", f"Cannot read the JSON file: {error}.")
        return {"origins": 0, "destinations": 0}
    _report_json_schema_issues(report, "odlayer", odlayer)
    if not isinstance(odlayer, dict):
        report.add("odlayer", "ERROR", "INVALID_ROOT", "The OD-layer JSON root must be an object.")
        return {"origins": 0, "destinations": 0}

    unknown_od_properties = [name for name in odlayer if name not in ODLAYER_PROPERTY_RULES]
    for name in unknown_od_properties:
        report.add("odlayer", "WARNING", "UNKNOWN_ODLAYER_PROPERTY", f"Unknown OD-layer property '{name}'.", record_type="root_property", record_id=name)

    origins = odlayer.get("ORIGINS")
    if not isinstance(origins, dict):
        report.add("odlayer", "ERROR", "INVALID_ORIGINS", "The ORIGINS block is missing or invalid.")
        counts = {"origins": 0, "destinations": 0}
    else:
        counts = {"origins": len(origins), "destinations": 0}
        for record_id, position in origins.items():
            if not _position_is_valid(position):
                report.add("odlayer", "ERROR", "INVALID_COORDINATE", f"The ORIGINS coordinate is missing or does not contain two finite numbers: {position!r}.", record_type="origins", record_id=record_id, target_path=_json_pointer("ORIGINS", record_id))

    destinations = odlayer.get("DESTINATIONS")
    if not isinstance(destinations, dict):
        report.add("odlayer", "ERROR", "INVALID_DESTINATIONS", "The DESTINATIONS block is missing or invalid.")
    else:
        counts["destinations"] = len(destinations)
        for record_id, position in destinations.items():
            if not _position_is_valid(position):
                report.add("odlayer", "ERROR", "INVALID_COORDINATE", f"The DESTINATIONS coordinate is missing or does not contain two finite numbers: {position!r}.", record_type="destinations", record_id=record_id, target_path=_json_pointer("DESTINATIONS", record_id))
    return counts


def write_simulation_demand(destination: Path, demand_result: dict[str, Any], report: QualityReport) -> bool:
    """Write a stable time-sorted copy only if all demand rows parse cleanly."""
    if report.count("ERROR", "demand"):
        report.add("demand", "INFO", "SIMULATION_EXPORT_NOT_WRITTEN", "The MnMS simulation-demand export was not created; review or correct the errors and rerun. No row was removed.")
        return False
    indexed_records = list(enumerate(demand_result["rows"]))
    indexed_records.sort(key=lambda item: (item[1]["departure_seconds"], item[0]))
    with destination.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.writer(output_file, delimiter=";", lineterminator="\n")
        writer.writerow(demand_result["header"])
        for _, record in indexed_records:
            writer.writerow(record["row"])
    return True


def _validate_declared_demand_row(
    header: list[str],
    indexes: dict[str, int],
    fields: list[str],
    source_row: int,
    record_id: str,
    report: QualityReport,
) -> None:
    """Validate declared field formats and schema-declared relationships."""
    values = {
        name: fields[indexes[name]].strip()
        for name in header
        if name in DEMAND_COLUMNS and name in indexes and indexes[name] < len(fields)
    }

    validators = {
        "space_separated_tokens": lambda value: bool(value.split()),
        "single_token": lambda value: not any(character.isspace() for character in value),
        "service_value_pairs": lambda value: all(
            ":" in token and all(token.split(":", 1))
            for token in value.split()
        ),
    }
    for name, value in values.items():
        rule = DEMAND_COLUMNS[name]
        if rule.validation is None or rule.validation in {
            "identifier", "departure_time", "coordinate",
        } or not value:
            continue
        validator = validators[rule.validation]
        if not validator(value):
            report.add(
                "demand",
                rule.invalid_severity,
                rule.issue_code or (
                    "INVALID_"
                    + re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
                ),
                rule.invalid_message or f"Value for {name} does not match its declared format.",
                record_id=record_id,
                source_row=source_row,
                target_path=name,
            )

    for constraint in DEMAND_CONSTRAINTS:
        constraint_type = constraint["type"]
        if constraint_type == "all_or_none":
            continue
        trigger = constraint.get("trigger", constraint.get("applyWhenAnyPopulated", []))
        if trigger and not any(values.get(name, "") for name in trigger):
            continue

        valid = True
        if constraint_type == "all_populated_when_any_populated":
            valid = all(values.get(name, "") for name in constraint["columns"])
        elif constraint_type == "token_count_relation":
            left = values.get(constraint["left"], "").split()
            right = values.get(constraint["right"], "").split()
            if left and right and constraint["leftCount"] == "right_plus_one":
                valid = len(left) == len(right) + 1
        elif constraint_type == "required_when_any_populated":
            valid = all(values.get(name, "") for name in constraint["required"])
        else:
            raise ValueError(f"Unsupported demand schema constraint: {constraint_type!r}.")

        if not valid:
            report.add(
                "demand",
                "ERROR",
                constraint["issueCode"],
                constraint["message"],
                record_id=record_id,
                source_row=source_row,
                target_path=",".join(constraint.get("columns", constraint.get("required", []))),
            )


# Parse demand, network, and OD-layer files, then validate cross-file consistency.
def parse_and_validate_all(
    demand_path: Path,
    network_path: Path,
    odlayer_path: Path,
    output_dir: Path,
    report: QualityReport,
) -> None:
    demand_result = preprocess_demand(demand_path, output_dir, report)
    network_result = validate_network(network_path, report)
    odlayer_result = validate_odlayer(odlayer_path, report)
    validate_cross_file_consistency(demand_path, network_path, odlayer_path, report)

    return demand_result, network_result, odlayer_result


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and _finite_number(value)


def _is_positive_number(value: Any) -> bool:
    return _is_finite_number(value) and float(value) > 0


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(_is_text(item) for item in value)


def _is_nested_string_lists(value: Any) -> bool:
    return isinstance(value, list) and all(_is_string_list(item) for item in value)
