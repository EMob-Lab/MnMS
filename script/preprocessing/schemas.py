"""Reference schemas and property classification for MnMS input validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator, ValidationError


PropertyKind = Literal["required", "recognized_optional", "deprecated"]


@dataclass(frozen=True)
class PropertyRule:
    """Validation metadata for one known CSV or JSON property."""

    name: str
    kind: PropertyKind
    expected_type: str
    description: str
    validation: str | None = None
    invalid_severity: str = "ERROR"
    issue_code: str | None = None
    invalid_message: str | None = None
    role: str | None = None


SCHEMA_DIR = Path(__file__).with_name("schemas")


def _read_schema(filename: str) -> dict[str, Any]:
    schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
    if not isinstance(schema, dict):
        raise ValueError(f"{filename} must contain a JSON object.")
    return schema


DEMAND_SCHEMA = _read_schema("demand.schema.json")
NETWORK_SCHEMA = _read_schema("network.schema.json")
ODLAYER_SCHEMA = _read_schema("odlayer.schema.json")

Draft202012Validator.check_schema(NETWORK_SCHEMA)
Draft202012Validator.check_schema(ODLAYER_SCHEMA)

NETWORK_VALIDATOR = Draft202012Validator(NETWORK_SCHEMA)
ODLAYER_VALIDATOR = Draft202012Validator(ODLAYER_SCHEMA)
JSON_SCHEMA_VALIDATORS = {
    "network": NETWORK_VALIDATOR,
    "odlayer": ODLAYER_VALIDATOR,
}


def _demand_rule(name: str, declaration: dict[str, Any]) -> PropertyRule:
    kind = declaration.get("category")
    if kind not in {"required", "recognized_optional", "deprecated"}:
        raise ValueError(f"Unknown category for demand column {name!r}: {kind!r}.")
    return PropertyRule(
        name=name,
        kind=kind,
        expected_type=str(declaration["type"]),
        description=str(declaration["description"]),
        validation=declaration.get("validation"),
        invalid_severity=declaration.get("invalidSeverity", "ERROR"),
        issue_code=declaration.get("issueCode"),
        invalid_message=declaration.get("invalidMessage"),
        role=declaration.get("role"),
    )


DEMAND_COLUMNS = {
    name: _demand_rule(name, declaration)
    for name, declaration in DEMAND_SCHEMA["columns"].items()
}
REQUIRED_DEMAND_COLUMNS = tuple(DEMAND_SCHEMA["mandatoryColumns"])
DEMAND_COLUMN_ORDER = tuple(DEMAND_SCHEMA["columnOrder"])
DEMAND_CONSTRAINTS = tuple(DEMAND_SCHEMA.get("constraints", []))
DEMAND_COLUMNS_BY_ROLE = {
    rule.role: name for name, rule in DEMAND_COLUMNS.items() if rule.role is not None
}
_DEMAND_ROLES = [rule.role for rule in DEMAND_COLUMNS.values() if rule.role is not None]
_SUPPORTED_DEMAND_VALIDATORS = {
    "identifier",
    "departure_time",
    "coordinate",
    "space_separated_tokens",
    "single_token",
    "service_value_pairs",
}
_SUPPORTED_DEMAND_CONSTRAINTS = {
    "all_or_none",
    "all_populated_when_any_populated",
    "token_count_relation",
    "required_when_any_populated",
}
if any(
    name not in DEMAND_COLUMNS or DEMAND_COLUMNS[name].kind != "required"
    for name in REQUIRED_DEMAND_COLUMNS
):
    raise ValueError("Every mandatory demand column must have a required declaration.")
if set(DEMAND_COLUMN_ORDER) != set(DEMAND_COLUMNS):
    raise ValueError("Demand columnOrder must list every declared column exactly once.")
if len(DEMAND_COLUMN_ORDER) != len(set(DEMAND_COLUMN_ORDER)):
    raise ValueError("Demand columnOrder contains duplicate column names.")
if set(REQUIRED_DEMAND_COLUMNS) - set(DEMAND_COLUMN_ORDER):
    raise ValueError("Every mandatory demand column must have a position in columnOrder.")
if len(_DEMAND_ROLES) != len(set(_DEMAND_ROLES)):
    raise ValueError("Demand column roles must be unique.")
if not {"identifier", "departure", "origin", "destination"}.issubset(DEMAND_COLUMNS_BY_ROLE):
    raise ValueError("Demand schema must declare identifier, departure, origin, and destination roles.")
for name, rule in DEMAND_COLUMNS.items():
    if rule.role is not None and rule.kind != "required":
        raise ValueError(f"Demand role {rule.role!r} must belong to a required column.")
    if rule.kind != "deprecated" and rule.validation is None:
        raise ValueError(f"Recognized demand column {name!r} must declare a validator.")
    if rule.validation is not None and rule.validation not in _SUPPORTED_DEMAND_VALIDATORS:
        raise ValueError(f"Unsupported validation {rule.validation!r} for demand column {name!r}.")
    if rule.invalid_severity not in {"ERROR", "WARNING"}:
        raise ValueError(f"Unsupported invalidSeverity for demand column {name!r}.")
for constraint in DEMAND_CONSTRAINTS:
    if constraint.get("type") not in _SUPPORTED_DEMAND_CONSTRAINTS:
        raise ValueError(f"Unsupported demand schema constraint: {constraint.get('type')!r}.")
FORCED_PATH_COLUMNS = tuple(
    column
    for constraint in DEMAND_CONSTRAINTS
    if constraint.get("type") == "all_or_none"
    for column in constraint["columns"]
)
if not FORCED_PATH_COLUMNS:
    raise ValueError("The demand schema must declare its all-or-none forced-path columns.")

COORDINATE_COLUMNS = tuple(
    name for name, rule in DEMAND_COLUMNS.items() if rule.validation == "coordinate"
)

_NETWORK_OBJECT_SCHEMAS = {
    "ROOT": NETWORK_SCHEMA,
    "ROADS": NETWORK_SCHEMA["$defs"]["roads"],
    "NODE": NETWORK_SCHEMA["$defs"]["node"],
    "SECTION": NETWORK_SCHEMA["$defs"]["section"],
    "STOP": NETWORK_SCHEMA["$defs"]["stop"],
    "ZONE": NETWORK_SCHEMA["$defs"]["zone"],
    "LAYER": NETWORK_SCHEMA["$defs"]["layer"],
    "LINE": NETWORK_SCHEMA["$defs"]["line"],
    "TRANSIT_LINK": NETWORK_SCHEMA["$defs"]["transitLink"],
}


def _schema_type_label(declaration: dict[str, Any]) -> str:
    schema_type = declaration.get("type")
    if isinstance(schema_type, list):
        return " or ".join(map(str, schema_type))
    if schema_type is not None:
        return str(schema_type)
    if "$ref" in declaration:
        return str(declaration["$ref"]).rsplit("/", 1)[-1]
    return "any value"


def _json_rules(schema: dict[str, Any]) -> dict[str, PropertyRule]:
    required = set(schema.get("required", []))
    return {
        name: PropertyRule(
            name=name,
            kind="required" if name in required else "recognized_optional",
            expected_type=_schema_type_label(declaration),
            description=str(declaration.get("description", "")),
        )
        for name, declaration in schema.get("properties", {}).items()
    }


NETWORK_PROPERTY_RULES = {
    category: _json_rules(schema)
    for category, schema in _NETWORK_OBJECT_SCHEMAS.items()
}
NETWORK_REQUIRED_PROPERTIES = {
    "ROADS": tuple(NETWORK_SCHEMA["$defs"]["roads"].get("required", [])),
}
NETWORK_OPTIONAL_PROPERTIES = tuple(
    name
    for name, rule in NETWORK_PROPERTY_RULES["ROOT"].items()
    if rule.kind == "recognized_optional"
)
ODLAYER_PROPERTY_RULES = _json_rules(ODLAYER_SCHEMA)
ODLAYER_REQUIRED_PROPERTIES = tuple(ODLAYER_SCHEMA.get("required", []))


def classify_demand_columns(header: list[str]) -> dict[str, Any]:
    """Classify a CSV header without renaming or modifying it."""
    classifications: dict[str, dict[str, str]] = {}
    for name in header:
        rule = DEMAND_COLUMNS.get(name)
        if rule is None:
            classifications[name] = {
                "category": "unknown",
                "expected_type": "unknown",
                "description": "Unknown property; MnMS does not define a standard interpretation.",
            }
        else:
            classifications[name] = {
                "category": rule.kind,
                "expected_type": rule.expected_type,
                "description": rule.description,
            }
    return {
        "required": [name for name in header if classifications[name]["category"] == "required"],
        "recognized_optional": [name for name in header if classifications[name]["category"] == "recognized_optional"],
        "deprecated": [name for name in header if classifications[name]["category"] == "deprecated"],
        "unknown": [name for name in header if classifications[name]["category"] == "unknown"],
        "classifications": classifications,
    }


def classify_json_properties(
    properties: dict[str, Any],
    category: str,
) -> dict[str, list[str]]:
    """Classify known and unknown properties using the declared JSON schema."""
    rules = NETWORK_PROPERTY_RULES.get(category, {})
    required = [name for name, rule in rules.items() if rule.kind == "required" and name not in properties]
    recognized = [name for name in properties if name in rules]
    unknown = [name for name in properties if name not in rules]
    return {
        "required": required,
        "recognized": recognized,
        "unknown": unknown,
    }


def json_schema_errors(payload: Any, dataset: Literal["network", "odlayer"]) -> list[ValidationError]:
    """Return deterministic JSON Schema violations for one parsed input."""
    validator = JSON_SCHEMA_VALIDATORS[dataset]
    return sorted(
        validator.iter_errors(payload),
        key=lambda error: (
            tuple(str(component) for component in error.absolute_path),
            error.message,
        ),
    )
