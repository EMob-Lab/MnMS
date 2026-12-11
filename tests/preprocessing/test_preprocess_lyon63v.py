"""Exercise the generic dataset preprocessor with synthetic cases and Lyon63V."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from script.preprocessing.preprocessing import (
    QualityReport,
    parse_coordinate,
    parse_departure,
    preprocess_demand,
    validate_network,
    validate_odlayer,
    validate_cross_file_consistency,
    write_derived_demand,
    write_simulation_demand,
)
from script.preprocessing.review_decisions import _set_json_pointer
from script.preprocessing.preprocess_dataset import main
from script.preprocessing.schemas import DEMAND_COLUMNS, PropertyRule
from script.preprocessing.schemas import (
    NETWORK_VALIDATOR,
    ODLAYER_VALIDATOR,
    REQUIRED_DEMAND_COLUMNS,
)


DEMAND_HEADER = "ID;DEPARTURE;ORIGIN;DESTINATION"
REFERENCE_DIR = Path(__file__).resolve().parents[2] / "script" / "preprocessing" / "reference_inputs"
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "script" / "preprocessing" / "schemas"


def write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def read_semicolon_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.reader(source, delimiter=";"))


def write_approved_decision(path: Path, issue_row: dict[str, str], corrected_value: str) -> Path:
    with path.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.DictWriter(
            destination,
            fieldnames=[
                "review_id",
                "target_path",
                "decision",
                "corrected_value",
                "reviewer",
                "validated_by",
                "rationale",
            ],
            delimiter=";",
        )
        writer.writeheader()
        writer.writerow({
            "review_id": issue_row["review_id"],
            "target_path": issue_row["target_path"],
            "decision": "CORRECT",
            "corrected_value": corrected_value,
            "reviewer": "domain-reviewer",
            "validated_by": "data-owner",
            "rationale": "Checked against the authoritative source.",
        })
    return path


def find_review_issue(path: Path, code: str) -> dict[str, str]:
    with path.open(encoding="utf-8", newline="") as source:
        return next(
            row for row in csv.DictReader(source, delimiter=";")
            if row["code"] == code
        )


def valid_network() -> dict:
    return {
        "ROADS": {
            "NODES": {
                "n0": {"id": "n0", "position": [0, 0]},
                "n1": {"id": "n1", "position": [1, 0]},
            },
            "SECTIONS": {
                "s01": {
                    "id": "s01",
                    "upstream": "n0",
                    "downstream": "n1",
                    "length": 1,
                }
            },
            "STOPS": {
                "stop0": {
                    "id": "stop0",
                    "section": "s01",
                    "relative_position": 0.5,
                    "absolute_position": [0.5, 0],
                },
                "stop1": {
                    "id": "stop1",
                    "section": "s01",
                    "relative_position": 1.0,
                    "absolute_position": [1, 0],
                },
            },
            "ZONES": {},
        },
        "LAYERS": [
            {"ID": "BUSLayer", "TYPE": "mnms.graph.layers.PublicTransportLayer", "VEH_TYPE": "mnms.vehicles.veh_type.Bus", "DEFAULT_SPEED": 10, "SERVICES": [], "LINES": [{"ID": "L1", "STOPS": ["stop0", "stop1"], "SECTIONS": [["s01"]], "TIMETABLE": ["08:00:00"], "BIDIRECTIONAL": False}]}
        ],
    }


def run_demand(tmp_path: Path, content: str):
    source = write_text(tmp_path / "demand.csv", content)
    output_dir = tmp_path / "processed"
    output_dir.mkdir()
    report = QualityReport()
    result = preprocess_demand(source, output_dir, report)
    return source, output_dir, report, result


def issue_codes(report: QualityReport, dataset: str | None = None) -> set[str]:
    return {issue["code"] for issue in report.issues if dataset is None or issue["dataset"] == dataset}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1 2", (1, 2)),
        ("  -1.25\t2e1  ", (-1.25, 20)),
    ],
)
def test_parse_coordinate_accepts_two_finite_numbers(value, expected):
    parsed = parse_coordinate(value)
    assert parsed is not None
    assert tuple(float(number) for number in parsed) == expected


@pytest.mark.parametrize("value", ["", "1", "1 2 3", "x 2", "NaN 2", "Infinity 0"])
def test_parse_coordinate_rejects_malformed_or_nonfinite_values(value):
    assert parse_coordinate(value) is None


@pytest.mark.parametrize(
    ("value", "valid"),
    [("00:00:00", True), ("23:59:59.5", True), ("24:00:00", False), ("8:00:00", False), ("08:60:00", False), ("", False)],
)
def test_parse_departure_strictly_checks_clock_time(value, valid):
    assert (parse_departure(value) is not None) is valid


def test_normalization_preserves_rows_and_optional_columns(tmp_path):
    source, output_dir, report, result = run_demand(
        tmp_path,
        "\ufeffID;DEPARTURE;ORIGIN;DESTINATION;NOTE\n"
        "u1;08:00:00; 001.00   2e0 ;3.5 4;keep this\n",
    )

    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    normalized = read_semicolon_csv(output_dir / "demand_normalized.csv")
    assert result["data_rows"] == 1
    assert normalized[1] == ["u1", "08:00:00", "1 2", "3.5 4", "keep this"]
    assert report.count("ERROR") == 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash


def test_short_and_identical_trips_are_never_filtered(tmp_path):
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER}\n"
        "same;08:00:00;1 1;1 1\n"
        "short;08:00:01;1 1;1.01 1\n",
    )

    rows = read_semicolon_csv(output_dir / "demand_normalized.csv")
    assert result["data_rows"] == 2
    assert len(rows) == 3
    assert report.count("ERROR") == 0
    assert [issue["code"] for issue in report.issues] == ["IDENTICAL_ORIGIN_DESTINATION"]


def test_repeated_ids_and_exact_duplicate_rows_are_warned_but_kept(tmp_path):
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER}\n"
        "dup;08:00:00;0 0;1 1\n"
        "dup;08:00:00;0 0;1 1\n"
        "dup;08:01:00;0 0;2 2\n",
    )

    assert result["data_rows"] == 3
    assert len(read_semicolon_csv(output_dir / "demand_normalized.csv")) == 4
    assert report.count("WARNING") == 5
    assert issue_codes(report) == {"REPEATED_ID", "EXACT_DUPLICATE_ROW"}
    assert report.count("ERROR") == 0


def test_unordered_departures_are_sorted_stably_only_in_simulation_copy(tmp_path):
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};NOTE\n"
        "late;08:02:00;0 0;1 1;first\n"
        "early-a;08:01:00;0 0;1 1;second\n"
        "early-b;08:01:00;0 0;1 1;third\n",
    )
    export = output_dir / "demand_for_simulation.csv"

    assert report.count("WARNING") == 2
    assert write_simulation_demand(export, result, report)
    assert [row[0] for row in read_semicolon_csv(export)[1:]] == ["early-a", "early-b", "late"]
    assert len(read_semicolon_csv(export)) == 4
    assert [row[0] for row in read_semicolon_csv(output_dir / "demand_normalized.csv")[1:]] == [
        "late",
        "early-a",
        "early-b",
    ]


@pytest.mark.parametrize("bad_origin", ["", "1", "x 2", "NaN 2", "Infinity 0", "1 2 3"])
def test_invalid_origin_is_reported_and_row_is_retained(tmp_path, bad_origin):
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER}\nu1;08:00:00;{bad_origin};3 4\n",
    )

    assert result["data_rows"] == 1
    assert len(read_semicolon_csv(output_dir / "demand_normalized.csv")) == 2
    assert report.count("ERROR") >= 1
    assert "MISSING_ORIGIN" in issue_codes(report) or "INVALID_ORIGIN" in issue_codes(report)
    assert not write_simulation_demand(output_dir / "simulation.csv", result, report)
    assert not (output_dir / "simulation.csv").exists()


@pytest.mark.parametrize("bad_departure", ["", "8:00:00", "24:00:00", "08:60:00", "yesterday"])
def test_invalid_departure_is_reported_and_row_is_retained(tmp_path, bad_departure):
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER}\nu1;{bad_departure};1 2;3 4\n",
    )

    assert result["data_rows"] == 1
    assert len(read_semicolon_csv(output_dir / "demand_normalized.csv")) == 2
    assert "MISSING_DEPARTURE" in issue_codes(report) or "INVALID_DEPARTURE" in issue_codes(report)


def test_missing_required_values_are_each_reported(tmp_path):
    _, _, report, result = run_demand(tmp_path, f"{DEMAND_HEADER}\n; ; ;\n")

    assert result["blocking_rows"] == 1
    assert {"MISSING_ID", "MISSING_DEPARTURE", "MISSING_ORIGIN", "MISSING_DESTINATION"} <= issue_codes(report)


@pytest.mark.parametrize("row", ["u1;08:00:00;1 2", "u1;08:00:00;1 2;3 4;extra"])
def test_wrong_column_count_is_reported_without_dropping_row(tmp_path, row):
    _, output_dir, report, result = run_demand(tmp_path, f"{DEMAND_HEADER}\n{row}\n")

    assert result["data_rows"] == 1
    assert result["blocking_rows"] == 1
    assert "COLUMN_COUNT_MISMATCH" in issue_codes(report)
    assert len(read_semicolon_csv(output_dir / "demand_normalized.csv")) == 2


def test_missing_required_header_marks_all_records_as_blocked(tmp_path):
    _, _, report, result = run_demand(tmp_path, "ID;DEPARTURE;ORIGIN\nu1;08:00:00;1 2\n")

    assert "MISSING_REQUIRED_COLUMN" in issue_codes(report)
    assert result["blocking_rows"] == 1


def test_duplicate_header_is_reported_without_column_rewrite(tmp_path):
    _, output_dir, report, result = run_demand(
        tmp_path,
        "ID;DEPARTURE;ORIGIN;DESTINATION;ORIGIN\nu1;08:00:00;1 2;3 4;5 6\n",
    )

    assert "DUPLICATE_COLUMN_NAMES" in issue_codes(report)
    assert result["blocking_rows"] == 1
    assert read_semicolon_csv(output_dir / "demand_normalized.csv")[1] == [
        "u1",
        "08:00:00",
        "1 2",
        "3 4",
        "5 6",
    ]


def test_empty_file_and_blank_record_are_explicit_errors(tmp_path):
    empty_source, empty_output, empty_report, empty_result = run_demand(tmp_path / "empty", "")
    assert empty_source.exists()
    assert empty_result["data_rows"] == 0
    assert "EMPTY_FILE" in issue_codes(empty_report)
    assert (empty_output / "demand_normalized.csv").read_text(encoding="utf-8") == ""

    _, blank_output, blank_report, blank_result = run_demand(tmp_path / "blank", f"{DEMAND_HEADER}\n\n")
    assert blank_result["data_rows"] == 1
    assert blank_result["blocking_rows"] == 1
    assert "EMPTY_ROW" in issue_codes(blank_report)
    assert len(read_semicolon_csv(blank_output / "demand_normalized.csv")) == 2


def test_network_valid_fixture_has_no_issues(tmp_path):
    source = write_json(tmp_path / "network.json", valid_network())
    report = QualityReport()

    counts = validate_network(source, report)

    assert counts == {"nodes": 2, "sections": 1, "stops": 2, "layers": 1}
    assert report.count("ERROR", "network") == 0
    assert report.count("WARNING", "network") == 0


@pytest.mark.parametrize(
    ("mutate", "expected_code"),
    [
        (lambda network: network["ROADS"]["NODES"]["n0"].update(position=[0]), "INVALID_NODE_POSITION"),
        (lambda network: network["ROADS"]["SECTIONS"]["s01"].update(upstream="absent"), "UNKNOWN_UPSTREAM_NODE"),
        (lambda network: network["ROADS"]["SECTIONS"]["s01"].update(length=-1), "NEGATIVE_SECTION_LENGTH"),
        (lambda network: network["ROADS"]["STOPS"]["stop0"].update(section="absent"), "UNKNOWN_STOP_SECTION"),
        (lambda network: network["LAYERS"][0]["LINES"][0].update(STOPS=["absent"]), "UNKNOWN_LINE_STOP"),
    ],
)
def test_network_semantic_errors_are_reported(tmp_path, mutate, expected_code):
    payload = valid_network()
    mutate(payload)
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert expected_code in issue_codes(report, "network")


def test_zero_length_section_and_out_of_range_stop_are_warnings(tmp_path):
    payload = valid_network()
    payload["ROADS"]["SECTIONS"]["s01"]["length"] = 0
    payload["ROADS"]["STOPS"]["stop0"]["relative_position"] = 1.5
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert {"ZERO_SECTION_LENGTH", "STOP_RELATIVE_POSITION_OUT_OF_RANGE"} <= issue_codes(report, "network")
    assert report.count("ERROR", "network") == 0


@pytest.mark.parametrize("payload", [[], {"OTHER": {}}])
def test_network_invalid_roots_and_missing_roads_are_reported(tmp_path, payload):
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert report.count("ERROR", "network") >= 1


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ({"ROADS": {"NODES": {}, "SECTIONS": {}}}, "INVALID_STOPS"),
        ({"ROADS": {"NODES": {}, "STOPS": {}}}, "INVALID_SECTIONS"),
        ({"ROADS": {"SECTIONS": {}, "STOPS": {}}}, "INVALID_NODES"),
    ],
)
def test_network_missing_roads_components_are_reported(tmp_path, payload, expected_code):
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert expected_code in issue_codes(report, "network")


def test_network_malformed_json_is_reported_without_exception(tmp_path):
    source = write_text(tmp_path / "network.json", '{"ROADS": ')
    report = QualityReport()

    counts = validate_network(source, report)

    assert counts == {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}
    assert "UNREADABLE_JSON" in issue_codes(report, "network")


def test_odlayer_bad_coordinate_is_reported_and_not_repaired(tmp_path):
    source = write_json(
        tmp_path / "odlayer.json",
        {"ORIGINS": {"o1": [1, 2]}, "DESTINATIONS": {"d1": [float("nan"), 2]}},
    )
    report = QualityReport()
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    counts = validate_odlayer(source, report)

    assert counts == {"origins": 1, "destinations": 1}
    assert "INVALID_COORDINATE" in issue_codes(report, "odlayer")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash


@pytest.mark.parametrize("payload", [[], {"ORIGINS": {}}])
def test_odlayer_missing_required_structure_is_reported(tmp_path, payload):
    source = write_json(tmp_path / "odlayer.json", payload)
    report = QualityReport()

    validate_odlayer(source, report)

    assert report.count("ERROR", "odlayer") >= 1


def test_summary_omits_outputs_that_were_not_created(tmp_path):
    output_dir = tmp_path / "out"
    result = main(
        [
            "--demand", str(tmp_path / "missing.csv"),
            "--network", str(tmp_path / "missing-network.json"),
            "--odlayer", str(tmp_path / "missing-od.json"),
            "--output-dir", str(output_dir),
        ]
    )

    assert result == 1
    summary = json.loads((output_dir / "preprocessing_summary.json").read_text(encoding="utf-8"))
    assert summary["outputs"] == [
        "demand_qa.csv",
        "network_qa.csv",
        "odlayer_qa.csv",
        "review_log.csv",
        "review_decisions_template.csv",
        "preprocessing_summary.json",
    ]
    assert not (output_dir / "demand_normalized.csv").exists()


def test_cli_accepts_non_lyon_paths_and_preserves_input_files(tmp_path):
    demand = write_text(tmp_path / "custom_demande.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    network = write_json(tmp_path / "custom_network.json", valid_network())
    odlayer = write_json(
        tmp_path / "custom_od.json",
        {"ORIGINS": {"o1": [1, 2]}, "DESTINATIONS": {"d1": [3, 4]}},
    )
    original_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (demand, network, odlayer)}
    output_dir = tmp_path / "custom_output"

    result = main(
        [
            "--demand",
            str(demand),
            "--network",
            str(network),
            "--odlayer",
            str(odlayer),
            "--output-dir",
            str(output_dir),
            "--write-simulation-demand",
        ]
    )

    assert result == 0
    assert (output_dir / demand.name).exists()
    assert (output_dir / network.name).exists()
    assert (output_dir / odlayer.name).exists()
    assert (output_dir / "demand_qa.csv").exists()
    assert (output_dir / "network_qa.csv").exists()
    assert (output_dir / "odlayer_qa.csv").exists()
    summary = json.loads((output_dir / "preprocessing_summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["demand_rows"] == 1
    assert summary["policy"]["records_automatically_deleted"] == 0
    assert summary["policy"]["derived_dataset_written"] is True
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in original_hashes.items())


def test_cli_accepts_a_dataset_directory_and_custom_filenames(tmp_path):
    input_dir = tmp_path / "another-city" / "raw"
    input_dir.mkdir(parents=True)
    demand = write_text(input_dir / "trips.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    network = write_json(input_dir / "streets.json", valid_network())
    odlayer = write_json(
        input_dir / "connectors.json",
        {"ORIGINS": {"o1": [1, 2]}, "DESTINATIONS": {"d1": [3, 4]}},
    )
    original_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (demand, network, odlayer)}

    result = main(
        [
            "--input-dir", str(input_dir),
            "--demand-file", "trips.csv",
            "--network-file", "streets.json",
            "--odlayer-file", "connectors.json",
            "--write-simulation-demand",
        ]
    )

    output_parent = input_dir / "PREPROCESSED"
    run_directories = list(output_parent.iterdir())
    assert len(run_directories) == 1
    output_dir = run_directories[0]
    assert result == 0
    assert (output_dir / "trips.csv").exists()
    assert (output_dir / "streets.json").exists()
    assert (output_dir / "connectors.json").exists()
    summary = json.loads((output_dir / "preprocessing_summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["demand_rows"] == 1
    assert {item["path"] for item in summary["inputs"].values()} == {
        str(demand.resolve()),
        str(network.resolve()),
        str(odlayer.resolve()),
    }
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in original_hashes.items())

    assert main([
        "--input-dir", str(input_dir),
        "--demand-file", "trips.csv",
        "--network-file", "streets.json",
        "--odlayer-file", "connectors.json",
    ]) == 0
    assert len(list(output_parent.iterdir())) == 2


def test_cli_refuses_output_paths_that_would_overwrite_an_input(tmp_path):
    input_dir = tmp_path / "dataset"
    input_dir.mkdir()
    write_text(input_dir / "demand_normalized.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    write_json(input_dir / "network.json", valid_network())
    write_json(input_dir / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})

    with pytest.raises(SystemExit, match="would overwrite an input file"):
        main(
            [
                "--input-dir",
                str(input_dir),
                "--demand-file",
                "demand_normalized.csv",
                "--output-dir",
                str(input_dir),
            ]
        )


def test_cli_invalid_demand_keeps_qa_but_blocks_derived_dataset(tmp_path):
    demand = write_text(tmp_path / "bad.csv", f"{DEMAND_HEADER}\nu1;not-a-time;1 2;3 4\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"

    result = main(
        [
            "--demand",
            str(demand),
            "--network",
            str(network),
            "--odlayer",
            str(odlayer),
            "--output-dir",
            str(output_dir),
            "--write-simulation-demand",
        ]
    )

    assert result == 1
    assert not (output_dir / demand.name).exists()
    assert not (output_dir / network.name).exists()
    assert not (output_dir / odlayer.name).exists()
    summary = json.loads((output_dir / "preprocessing_summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["demand_rows_with_blocking_issues"] == 1
    assert summary["policy"]["records_automatically_deleted"] == 0
    assert summary["policy"]["derived_dataset_written"] is False
    review_rows = read_semicolon_csv(output_dir / "review_log.csv")
    assert review_rows[0] == [
        "review_id",
        "dataset",
        "record_type",
        "record_id",
        "source_row",
        "target_path",
        "severity",
        "code",
        "message",
        "review_guidance",
    ]
    assert any("INVALID_DEPARTURE" in row for row in review_rows)
    decision_rows = read_semicolon_csv(output_dir / "review_decisions_template.csv")
    assert decision_rows[0] == [
        "review_id",
        "target_path",
        "decision",
        "corrected_value",
        "reviewer",
        "validated_by",
        "rationale",
    ]
    assert all(not value for row in decision_rows[1:] for value in row[2:])


def test_cli_malformed_csv_is_reported_without_uncaught_exception(tmp_path):
    demand = write_text(tmp_path / "broken.csv", f'{DEMAND_HEADER}\nu1;08:00:00;"unterminated;3 4\n')
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"

    result = main(
        [
            "--demand",
            str(demand),
            "--network",
            str(network),
            "--odlayer",
            str(odlayer),
            "--output-dir",
            str(output_dir),
        ]
    )

    assert result == 1
    qa_rows = read_semicolon_csv(output_dir / "demand_qa.csv")
    assert any("CSV_PARSE_ERROR" in row for row in qa_rows)


def test_preprocess_real_lyon63v_inputs_without_modifying_them(tmp_path):
    repository_root = Path(__file__).resolve().parents[2]
    inputs = repository_root / "examples" / "Lyon63V" / "INPUTS"
    demand = inputs / "demand-Lyon63V-coords.csv"
    network = inputs / "network-Lyon63V.json"
    odlayer = inputs / "odlayer-Lyon63V.json"
    if not all(path.is_file() for path in (demand, network, odlayer)):
        pytest.skip("The Lyon63V dataset is not present in this checkout.")

    original_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (demand, network, odlayer)}
    output_dir = tmp_path / "lyon63v"
    script = repository_root / "script" / "preprocessing" / "preprocess_dataset.py"
    subprocess.run(
        [
            sys.executable,
            str(script),
            "--input-dir",
            str(inputs),
            "--demand-file",
            demand.name,
            "--network-file",
            network.name,
            "--odlayer-file",
            odlayer.name,
            "--output-dir",
            str(output_dir),
            "--write-simulation-demand",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    source_row_count = len(read_semicolon_csv(demand))
    assert len(read_semicolon_csv(output_dir / demand.name)) == source_row_count
    assert (output_dir / network.name).is_file()
    assert (output_dir / odlayer.name).is_file()
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in original_hashes.items())


def test_mandatory_column_order_is_warning_not_error(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        "DEPARTURE;ID;ORIGIN;DESTINATION\n08:00:00;u1;1 2;3 4\n",
    )

    assert result["data_rows"] == 1
    assert report.count("ERROR") == 0
    assert "MANDATORY_COLUMN_ORDER" in issue_codes(report)


def test_known_optional_columns_are_not_unknown(tmp_path):
    _, _, report, _ = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};MOBILITY SERVICES;PATH_NODES;PATH_LINKS;CHOSEN SERVICES\n"
        "u1;08:00:00;1 2;3 4;BUS MS;N0 N1;L0 L1;BUS_MS:BUS\n",
    )

    assert "UNKNOWN_OPTIONAL_COLUMN" not in issue_codes(report)


def test_unknown_optional_column_is_warning(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};DATA_SOURCE\nu1;08:00:00;1 2;3 4;survey_2026\n",
    )

    assert result["data_rows"] == 1
    assert "UNKNOWN_OPTIONAL_COLUMN" in issue_codes(report)
    assert report.count("ERROR") == 0


def test_deprecated_optional_column_is_warning(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};PATH\nu1;08:00:00;1 2;3 4;N0 N1\n",
    )

    assert result["data_rows"] == 1
    assert "DEPRECATED_OPTIONAL_COLUMN" in issue_codes(report)
    assert report.count("ERROR") == 0


def test_incomplete_forced_path_columns_are_error(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};PATH_NODES;PATH_LINKS\nu1;08:00:00;1 2;3 4;N0 N1;L0\n",
    )

    assert result["data_rows"] == 1
    assert "INCOMPLETE_FORCED_PATH_COLUMNS" in issue_codes(report)


def test_unknown_network_root_property_is_warning(tmp_path):
    payload = valid_network()
    payload["EXPERIMENTAL_METADATA"] = {"source": "external"}
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "UNKNOWN_NETWORK_PROPERTY" in issue_codes(report, "network")
    assert report.count("ERROR", "network") == 0


def test_unknown_roads_property_is_warning(tmp_path):
    payload = valid_network()
    payload["ROADS"]["EXPERIMENTAL_DATA"] = {"value": 1}
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "UNKNOWN_ROADS_PROPERTY" in issue_codes(report, "network")
    assert report.count("ERROR", "network") == 0


@pytest.mark.parametrize(
    ("mutate", "expected_code"),
    [
        (lambda network: network["ROADS"]["NODES"]["n0"].update(metadata="experiment"), "UNKNOWN_NODE_PROPERTY"),
        (lambda network: network["ROADS"]["SECTIONS"]["s01"].update(metadata="experiment"), "UNKNOWN_SECTION_PROPERTY"),
        (lambda network: network["ROADS"]["STOPS"]["stop0"].update(metadata="experiment"), "UNKNOWN_STOP_PROPERTY"),
    ],
)
def test_unknown_child_network_property_is_warning(tmp_path, mutate, expected_code):
    payload = valid_network()
    mutate(payload)
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert expected_code in issue_codes(report, "network")
    assert report.count("ERROR", "network") == 0


def test_unknown_odlayer_property_is_warning(tmp_path):
    payload = {"ORIGINS": {"o1": [1, 2]}, "DESTINATIONS": {"d1": [3, 4]}, "EXPERIMENTAL_METADATA": "v1"}
    source = write_json(tmp_path / "odlayer.json", payload)
    report = QualityReport()

    validate_odlayer(source, report)

    assert "UNKNOWN_ODLAYER_PROPERTY" in issue_codes(report, "odlayer")
    assert report.count("ERROR", "odlayer") == 0


def test_duplicate_odlayer_json_key_is_error(tmp_path):
    source = write_text(
        tmp_path / "odlayer.json",
        '{"ORIGINS":{"o1":[1,2]},"ORIGINS":{"o2":[3,4]},"DESTINATIONS":{"d1":[5,6]}}',
    )
    report = QualityReport()

    validate_odlayer(source, report)

    assert "DUPLICATE_JSON_KEY" in issue_codes(report, "odlayer")


def test_cross_file_unknown_node_reference_is_error(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;08:00:00;missing_origin;d1\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {"d1": [1, 0]}})
    report = QualityReport()

    validate_cross_file_consistency(demand, network, odlayer, report)

    assert "UNKNOWN_DESTINATION_REFERENCE" not in issue_codes(report)
    assert "UNKNOWN_ORIGIN_REFERENCE" in issue_codes(report)


def test_cross_file_coordinates_outside_network_bounds_are_warning(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;08:00:00;-100 -100;200 200\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    report = QualityReport()

    validate_cross_file_consistency(demand, network, odlayer, report)

    assert "DEMAND_COORDINATE_OUT_OF_NETWORK_BOUNDS" in issue_codes(report)


def test_mobility_services_optional_column_accepts_space_separated_names(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};MOBILITY SERVICES\nu1;08:00:00;1 2;3 4;CAR BUS\n",
    )

    assert result["data_rows"] == 1
    assert "INVALID_MOBILITY_SERVICES" not in issue_codes(report)


def test_forced_path_nodes_links_consistency_is_reported(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};PATH_NODES;PATH_LINKS;CHOSEN SERVICES\n"
        "u1;08:00:00;1 2;3 4;N0 N1 N2;L0;CAR:CAR",
    )

    assert result["data_rows"] == 1
    assert "INCONSISTENT_FORCED_PATH_LENGTH" in issue_codes(report)


def test_malformed_chosen_services_format_is_reported(tmp_path):
    _, _, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};PATH_NODES;PATH_LINKS;CHOSEN SERVICES\n"
        "u1;08:00:00;1 2;3 4;N0 N1;L0;CAR",
    )

    assert result["data_rows"] == 1
    assert "INVALID_CHOSEN_SERVICES" in issue_codes(report)


def test_network_zone_and_transit_properties_are_classified_without_unknown_warning(tmp_path):
    payload = valid_network()
    payload["ROADS"]["ZONES"] = {"Z1": {"id": "Z1", "sections": ["s01"]}}
    payload["TRANSIT"] = [{"ID": "TL1", "UPSTREAM": "n0", "DOWNSTREAM": "n1", "LENGTH": 1, "COSTS": {}}]
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "UNKNOWN_NETWORK_PROPERTY" not in issue_codes(report, "network")


def test_invalid_layer_default_speed_is_error(tmp_path):
    payload = valid_network()
    payload["LAYERS"][0]["DEFAULT_SPEED"] = "fast"
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "INVALID_LAYER_DEFAULT_SPEED" in issue_codes(report, "network")


def test_invalid_line_timetable_and_bidirectional_are_errors(tmp_path):
    payload = valid_network()
    line = payload["LAYERS"][0]["LINES"][0]
    line["TIMETABLE"] = ["not-a-time"]
    line["BIDIRECTIONAL"] = "yes"
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "INVALID_LINE_TIMETABLE_VALUE" in issue_codes(report, "network")
    assert "INVALID_LINE_BIDIRECTIONAL" in issue_codes(report, "network")


def test_invalid_line_stop_and_section_references_are_errors(tmp_path):
    payload = valid_network()
    line = payload["LAYERS"][0]["LINES"][0]
    line["STOPS"] = ["missing_stop"]
    line["SECTIONS"] = [["missing_section"]]
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "UNKNOWN_LINE_STOP" in issue_codes(report, "network")
    assert "UNKNOWN_LINE_SECTION" in issue_codes(report, "network")


def test_invalid_zone_sections_are_error(tmp_path):
    payload = valid_network()
    payload["ROADS"]["ZONES"] = {"Z1": {"id": "Z1", "sections": ["missing_section"]}}
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "UNKNOWN_ZONE_SECTION" in issue_codes(report, "network")


def test_invalid_transit_link_types_are_errors(tmp_path):
    payload = valid_network()
    payload["TRANSIT"] = [{"ID": "TL1", "UPSTREAM": "n0", "DOWNSTREAM": "n1", "LENGTH": "long", "COSTS": []}]
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert "INVALID_TRANSIT_LENGTH" in issue_codes(report, "network")
    assert "INVALID_TRANSIT_COSTS" in issue_codes(report, "network")


def test_reference_schema_files_are_valid_json():
    for schema_name in ("demand.schema.json", "network.schema.json", "odlayer.schema.json"):
        payload = json.loads((SCHEMA_DIR / schema_name).read_text(encoding="utf-8"))
        assert isinstance(payload, dict)


def test_reference_demand_csv_matches_declared_mandatory_columns(tmp_path):
    demand = (REFERENCE_DIR / "demand.csv").read_text(encoding="utf-8")
    lines = demand.splitlines()
    header = lines[0].split(";")

    assert header[:len(REQUIRED_DEMAND_COLUMNS)] == list(REQUIRED_DEMAND_COLUMNS)
    assert len(lines) == 2

    _, _, report, result = run_demand(tmp_path, demand)

    assert result["data_rows"] == 1
    assert report.count("ERROR") == 0


def test_reference_demand_invalid_variant_uses_declared_validation(tmp_path):
    demand = (REFERENCE_DIR / "demand.csv").read_text(encoding="utf-8")
    _, _, report, result = run_demand(tmp_path, demand.replace("08:00:00", "not-a-time"))

    assert result["data_rows"] == 1
    assert "INVALID_DEPARTURE" in issue_codes(report)


def test_reference_network_and_odlayer_pass_generic_validation(tmp_path):
    demand = REFERENCE_DIR / "demand.csv"
    network = REFERENCE_DIR / "network.json"
    odlayer = REFERENCE_DIR / "odlayer.json"
    output_dir = tmp_path / "reference_output"

    assert NETWORK_VALIDATOR.is_valid(json.loads(network.read_text(encoding="utf-8")))
    assert ODLAYER_VALIDATOR.is_valid(json.loads(odlayer.read_text(encoding="utf-8")))

    result = main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(output_dir),
        "--write-simulation-demand",
    ])

    assert result == 0
    assert (output_dir / demand.name).exists()
    assert (output_dir / network.name).exists()


@pytest.mark.parametrize(
    ("mutate", "expected_path"),
    [
        (lambda network: network["ROADS"]["NODES"]["n0"].pop("id"), "ROADS.NODES.n0.id"),
        (lambda network: network["ROADS"]["STOPS"]["stop0"].pop("section"), "ROADS.STOPS.stop0.section"),
        (lambda network: network["ROADS"]["SECTIONS"]["s01"].update(length="long"), "ROADS.SECTIONS.s01.length"),
    ],
)
def test_network_reference_fixture_invalid_variants_use_declared_schema(tmp_path, mutate, expected_path):
    payload = json.loads((REFERENCE_DIR / "network.json").read_text(encoding="utf-8"))
    mutate(payload)
    source = write_json(tmp_path / "network.json", payload)
    report = QualityReport()

    validate_network(source, report)

    assert any(
        expected_path.replace(".", "/") in issue["target_path"]
        for issue in report.issues
    )


@pytest.mark.parametrize(
    ("mutate", "expected_path"),
    [
        (lambda odlayer: odlayer.pop("ORIGINS"), "ORIGINS"),
        (lambda odlayer: odlayer["DESTINATIONS"].update(DESTINATION_REF=[100, "east"]), "DESTINATIONS.DESTINATION_REF"),
    ],
)
def test_odlayer_reference_fixture_invalid_variants_use_declared_schema(tmp_path, mutate, expected_path):
    payload = json.loads((REFERENCE_DIR / "odlayer.json").read_text(encoding="utf-8"))
    mutate(payload)
    source = write_json(tmp_path / "odlayer.json", payload)
    report = QualityReport()

    validate_odlayer(source, report)

    assert any(
        issue["code"] == "SCHEMA_VALIDATION_ERROR" and expected_path in issue["record_id"]
        for issue in report.issues
    )


def test_derived_demand_orders_known_columns_and_preserves_cells(tmp_path):
    source, output_dir, report, result = run_demand(
        tmp_path,
        "NOTE;DESTINATION;DEPARTURE;ORIGIN;ID;MOBILITY SERVICES\n"
        "keep-late; 3 4 ; 08:02:00 ;001.0   2e0; late-id ;CAR BUS\n"
        "keep-early; 5 6 ;08:01:00;7 8; early-id ;BUS\n",
    )
    destination = output_dir / "derived.csv"

    assert report.count("ERROR") == 0
    write_derived_demand(destination, result)

    assert read_semicolon_csv(destination) == [
        ["ID", "DEPARTURE", "ORIGIN", "DESTINATION", "MOBILITY SERVICES", "NOTE"],
        [" early-id ", "08:01:00", "7 8", " 5 6 ", "BUS", "keep-early"],
        [" late-id ", " 08:02:00 ", "001.0   2e0", " 3 4 ", "CAR BUS", "keep-late"],
    ]
    assert source.is_file()


def test_new_declared_optional_column_uses_generic_validator_and_order(tmp_path, monkeypatch):
    monkeypatch.setitem(
        DEMAND_COLUMNS,
        "SINGLE_TAG",
        PropertyRule(
            "SINGLE_TAG",
            "recognized_optional",
            "single identifier",
            "A declared test property.",
            validation="single_token",
            invalid_severity="WARNING",
        ),
    )
    monkeypatch.setattr(
        "script.preprocessing.preprocessing.DEMAND_COLUMN_ORDER",
        tuple(name for name in DEMAND_COLUMNS if name != "SINGLE_TAG") + ("SINGLE_TAG",),
    )
    _, output_dir, report, result = run_demand(
        tmp_path,
        f"{DEMAND_HEADER};SINGLE_TAG\nu1;08:00:00;1 2;3 4;two values\n",
    )
    destination = output_dir / "derived.csv"

    assert "UNKNOWN_OPTIONAL_COLUMN" not in issue_codes(report)
    assert "INVALID_SINGLE_TAG" in issue_codes(report)
    write_derived_demand(destination, result)
    assert read_semicolon_csv(destination)[0][-1] == "SINGLE_TAG"


def test_cli_warning_only_exports_unknown_columns_unchanged(tmp_path):
    demand = write_text(
        tmp_path / "trips.csv",
        f"{DEMAND_HEADER};MYSTERY\nu1;08:00:00;1 2;3 4;preserve-me\n",
    )
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"

    result = main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(output_dir),
    ])

    assert result == 0
    assert read_semicolon_csv(output_dir / demand.name) == [
        ["ID", "DEPARTURE", "ORIGIN", "DESTINATION", "MYSTERY"],
        ["u1", "08:00:00", "1 2", "3 4", "preserve-me"],
    ]
    summary = json.loads((output_dir / "preprocessing_summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["warnings"] >= 1
    assert summary["policy"]["derived_dataset_written"] is True


def test_network_error_blocks_all_derived_files_but_keeps_logs(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    network_payload = valid_network()
    network_payload["ROADS"]["SECTIONS"]["s01"]["upstream"] = "missing"
    network = write_json(tmp_path / "network.json", network_payload)
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"

    result = main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(output_dir),
    ])

    assert result == 1
    assert not any((output_dir / name).exists() for name in (demand.name, network.name, odlayer.name))
    assert (output_dir / "network_qa.csv").is_file()
    assert (output_dir / "review_log.csv").is_file()
    assert "UNKNOWN_UPSTREAM_NODE" in issue_codes_from_csv(output_dir / "network_qa.csv")


def issue_codes_from_csv(path: Path) -> set[str]:
    with path.open(encoding="utf-8", newline="") as source:
        return {row["code"] for row in csv.DictReader(source, delimiter=";")}


def test_validated_demand_decision_is_applied_and_revalidated(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;not-a-time;1 2;3 4\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    first_output = tmp_path / "first"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(first_output),
    ]) == 1
    issue = find_review_issue(first_output / "review_log.csv", "INVALID_DEPARTURE")
    decisions = write_approved_decision(tmp_path / "decisions.csv", issue, "08:30:00")
    second_output = tmp_path / "second"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(second_output),
        "--decisions-file", str(decisions),
    ]) == 0
    assert read_semicolon_csv(second_output / demand.name)[1][1] == "08:30:00"
    assert "CORRECTION_APPLIED" in issue_codes_from_csv(second_output / "demand_qa.csv")
    assert "not-a-time" in demand.read_text(encoding="utf-8")


def test_validated_json_reference_decision_is_applied_and_revalidated(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    network_payload = valid_network()
    network_payload["ROADS"]["SECTIONS"]["s01"]["upstream"] = "missing"
    network = write_json(tmp_path / "network.json", network_payload)
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    first_output = tmp_path / "first"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(first_output),
    ]) == 1
    issue = find_review_issue(first_output / "review_log.csv", "UNKNOWN_UPSTREAM_NODE")
    decisions = write_approved_decision(tmp_path / "decisions.csv", issue, '"n0"')
    second_output = tmp_path / "second"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(second_output),
        "--decisions-file", str(decisions),
    ]) == 0
    copied_network = json.loads((second_output / network.name).read_text(encoding="utf-8"))
    assert copied_network["ROADS"]["SECTIONS"]["s01"]["upstream"] == "n0"
    assert json.loads(network.read_text(encoding="utf-8"))["ROADS"]["SECTIONS"]["s01"]["upstream"] == "missing"


def test_json_corrections_cannot_remove_existing_keys_or_array_items():
    payload = {"record": {"values": [1, 2], "keep": "old"}}

    with pytest.raises(ValueError, match="remove existing JSON keys or array items"):
        _set_json_pointer(payload, "/record", {"values": [1], "keep": "old"})
    with pytest.raises(ValueError, match="remove existing JSON keys or array items"):
        _set_json_pointer(payload, "/record/values", [1])

    _set_json_pointer(payload, "/record/keep", "corrected")
    _set_json_pointer(payload, "/record/new-field", "added")
    assert payload == {"record": {"values": [1, 2], "keep": "corrected", "new-field": "added"}}


def test_review_decisions_with_missing_input_are_reported_without_crashing(tmp_path):
    missing_demand = tmp_path / "missing.csv"
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    decisions = write_text(tmp_path / "decisions.csv", "review_id;target_path;decision;corrected_value;reviewer;validated_by;rationale\n")
    output_dir = tmp_path / "out"

    assert main([
        "--demand", str(missing_demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(output_dir),
        "--decisions-file", str(decisions),
    ]) == 1
    assert "DECISIONS_INPUT_NOT_FOUND" in issue_codes_from_csv(output_dir / "review_log.csv")


def test_output_directory_with_existing_content_is_refused(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;08:00:00;1 2;3 4\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    sentinel = write_text(output_dir / "previous-run.txt", "keep")

    with pytest.raises(SystemExit, match="not empty"):
        main([
            "--demand", str(demand),
            "--network", str(network),
            "--odlayer", str(odlayer),
            "--output-dir", str(output_dir),
        ])

    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_missing_required_column_blocks_derived_dataset(tmp_path):
    demand = write_text(tmp_path / "demand.csv", "ID;DEPARTURE;ORIGIN\nu1;08:00:00;1 2\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    output_dir = tmp_path / "out"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(output_dir),
    ]) == 1
    assert not any((output_dir / name).exists() for name in (demand.name, network.name, odlayer.name))
    assert "MISSING_REQUIRED_COLUMN" in issue_codes_from_csv(output_dir / "demand_qa.csv")


def test_unvalidated_review_decision_does_not_create_dataset(tmp_path):
    demand = write_text(tmp_path / "demand.csv", f"{DEMAND_HEADER}\nu1;not-a-time;1 2;3 4\n")
    network = write_json(tmp_path / "network.json", valid_network())
    odlayer = write_json(tmp_path / "odlayer.json", {"ORIGINS": {}, "DESTINATIONS": {}})
    first_output = tmp_path / "first"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(first_output),
    ]) == 1
    issue = find_review_issue(first_output / "review_log.csv", "INVALID_DEPARTURE")
    decisions = tmp_path / "unvalidated.csv"
    with decisions.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.DictWriter(
            destination,
            fieldnames=["review_id", "target_path", "decision", "corrected_value", "reviewer", "validated_by", "rationale"],
            delimiter=";",
        )
        writer.writeheader()
        writer.writerow({
            "review_id": issue["review_id"],
            "target_path": issue["target_path"],
            "decision": "CORRECT",
            "corrected_value": "08:30:00",
            "reviewer": "reviewer",
            "validated_by": "",
            "rationale": "Not validated.",
        })
    second_output = tmp_path / "second"

    assert main([
        "--demand", str(demand),
        "--network", str(network),
        "--odlayer", str(odlayer),
        "--output-dir", str(second_output),
        "--decisions-file", str(decisions),
    ]) == 1
    assert not (second_output / demand.name).exists()
    assert "INCOMPLETE_REVIEW_DECISION" in issue_codes_from_csv(second_output / "review_log.csv")
