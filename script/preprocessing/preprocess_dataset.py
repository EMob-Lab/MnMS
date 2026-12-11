"""Command-line entry point for preprocessing one MnMS dataset directory.

The reusable validation and transformation functions live in ``preprocessing.py``.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__:
    from .preprocessing import (
        QualityReport,
        preprocess_demand,
        sha256_file,
        validate_network,
        validate_odlayer,
        validate_cross_file_consistency,
        write_derived_demand,
        write_review_logs,
    )
    from .review_decisions import apply_review_decisions
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from script.preprocessing.preprocessing import (
        QualityReport,
        preprocess_demand,
        sha256_file,
        validate_network,
        validate_odlayer,
        validate_cross_file_consistency,
        write_derived_demand,
        write_review_logs,
    )
    from script.preprocessing.review_decisions import apply_review_decisions


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check and prepare an MnMS dataset without modifying source files or deleting records. "
            "Provide an input directory and, if needed, custom input filenames."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--input-dir", type=Path, help="Directory containing the three input files")
    parser.add_argument("--demand-file", default="demand.csv", help="Demand CSV filename inside --input-dir")
    parser.add_argument("--network-file", default="network.json", help="Network JSON filename inside --input-dir")
    parser.add_argument("--odlayer-file", default="odlayer.json", help="OD-layer JSON filename inside --input-dir")
    parser.add_argument("--demand", type=Path, help="Explicit demand CSV path (alternative to --input-dir)")
    parser.add_argument("--network", type=Path, help="Explicit network JSON path (alternative to --input-dir)")
    parser.add_argument("--odlayer", type=Path, help="Explicit OD-layer JSON path (alternative to --input-dir)")
    parser.add_argument("--output-dir", type=Path, help="Output directory; defaults to a unique run directory under <input-dir>/PREPROCESSED")
    parser.add_argument("--decisions-file", type=Path, help="Validated review decisions CSV to apply to temporary copies before revalidation")
    parser.add_argument(
        "--write-simulation-demand",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def _unique_run_directory(parent: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    candidate = parent / f"run_{timestamp}"
    suffix = 1
    while candidate.exists():
        candidate = parent / f"run_{timestamp}_{suffix}"
        suffix += 1
    return candidate


def _resolve_input_paths(
    args: argparse.Namespace,
) -> tuple[dict[str, Path], Path, Path | None]:
    explicit = (args.demand, args.network, args.odlayer)
    if args.input_dir is not None and any(path is not None for path in explicit):
        raise SystemExit("Use either --input-dir or --demand/--network/--odlayer, not both.")
    if args.input_dir is None:
        if not all(path is not None for path in explicit):
            raise SystemExit("Provide --input-dir or all three options --demand, --network, and --odlayer.")
        paths = {name: path.expanduser().resolve() for name, path in zip(("demand", "network", "odlayer"), explicit)}
        default_output = None
    else:
        input_dir = args.input_dir.expanduser().resolve()
        paths = {
            "demand": input_dir / args.demand_file,
            "network": input_dir / args.network_file,
            "odlayer": input_dir / args.odlayer_file,
        }
        default_output = _unique_run_directory(input_dir / "PREPROCESSED")

    output_dir = args.output_dir.expanduser().resolve() if args.output_dir else default_output
    if output_dir is None:
        raise SystemExit("When using explicit input paths, also provide --output-dir.")

    generated_names = (
        *(path.name for path in paths.values()),
        "demand_qa.csv",
        "network_qa.csv",
        "odlayer_qa.csv",
        "review_log.csv",
        "review_decisions_template.csv",
        "preprocessing_summary.json",
    )
    if len({path.name for path in paths.values()}) != len(paths):
        raise SystemExit("Input basenames must be distinct to create a self-contained derived dataset.")
    source_paths = {path.resolve() for path in paths.values()}
    collisions = [name for name in generated_names if (output_dir / name).resolve() in source_paths]
    if collisions:
        raise SystemExit(
            "The output directory would overwrite an input file ("
            + ", ".join(collisions)
            + "). Choose a different --output-dir."
        )
    if args.output_dir and output_dir.exists() and (
        not output_dir.is_dir() or any(output_dir.iterdir())
    ):
        raise SystemExit(f"The output directory is not empty or is not a directory: {output_dir}. Choose a new directory.")
    decisions_path = args.decisions_file.expanduser().resolve() if args.decisions_file else None
    return paths, output_dir, decisions_path


def _validate_inputs(
    input_paths: dict[str, Path],
    working_dir: Path,
) -> tuple[QualityReport, dict[str, Any], dict[str, int], dict[str, int]]:
    report = QualityReport()
    demand_result: dict[str, Any] = {"data_rows": 0, "header": [], "rows": [], "blocking_rows": 0}
    network_counts = {"nodes": 0, "sections": 0, "stops": 0, "layers": 0}
    od_counts = {"origins": 0, "destinations": 0}
    for name, path in input_paths.items():
        if not path.is_file():
            report.add(name, "ERROR", "FILE_NOT_FOUND", f"File not found: {path}.", record_type="file")

    demand_path = input_paths["demand"]
    network_path = input_paths["network"]
    odlayer_path = input_paths["odlayer"]
    if demand_path.is_file():
        try:
            demand_result = preprocess_demand(
                demand_path, working_dir, report, write_normalized=False
            )
        except csv.Error as error:
            report.add("demand", "ERROR", "CSV_PARSE_ERROR", f"Malformed CSV: {error}.", record_type="file")
        except (OSError, UnicodeError) as error:
            report.add("demand", "ERROR", "READ_ERROR", f"Cannot process CSV: {error}.", record_type="file")
    if network_path.is_file():
        network_counts = validate_network(network_path, report)
    if odlayer_path.is_file():
        od_counts = validate_odlayer(odlayer_path, report)
    validate_cross_file_consistency(demand_path, network_path, odlayer_path, report)
    return report, demand_result, network_counts, od_counts


def run_preprocessing(
    input_paths: dict[str, Path],
    output_dir: Path,
    decisions_path: Path | None = None,
) -> int:
    """Validate inputs and export a complete derived dataset only when error-free."""
    for path in input_paths.values():
        if (output_dir / path.name).resolve() == path.resolve():
            raise SystemExit(f"Derived output would overwrite an input file: {path}.")
    if output_dir.exists():
        if not output_dir.is_dir() or any(output_dir.iterdir()):
            raise SystemExit(f"The output directory is not empty or is not a directory: {output_dir}. Choose a new directory.")
    else:
        try:
            output_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError as error:
            raise SystemExit(f"The output directory already exists: {output_dir}. Choose a new directory.") from error

    input_metadata: dict[str, dict[str, str]] = {}
    for name, path in input_paths.items():
        if path.is_file():
            input_metadata[name] = {"path": str(path.resolve()), "sha256": sha256_file(path)}

    with tempfile.TemporaryDirectory(prefix="mnms-preprocessing-") as temporary_directory:
        temporary_path = Path(temporary_directory)
        report, demand_result, network_counts, od_counts = _validate_inputs(input_paths, temporary_path)
        working_paths = input_paths
        applied_issues: list[dict[str, str]] = []

        if decisions_path is not None:
            decision_issue_start = len(report.issues)
            candidate_paths = {
                name: temporary_path / path.name
                for name, path in input_paths.items()
            }
            applied_issues = apply_review_decisions(
                input_paths,
                candidate_paths,
                decisions_path,
                report,
            )
            decision_issues = report.issues[decision_issue_start:]
            working_paths = candidate_paths
            report, demand_result, network_counts, od_counts = _validate_inputs(
                working_paths, temporary_path
            )
            report.issues.extend(decision_issues)
            for issue in applied_issues:
                report.add(
                    issue["dataset"],
                    "INFO",
                    "CORRECTION_APPLIED",
                    f"Validated correction applied to a derived copy for {issue['code']}.",
                    record_type=issue["record_type"],
                    record_id=issue["record_id"],
                    source_row=issue["source_row"],
                    target_path=issue["target_path"],
                )

        dataset_written = report.count("ERROR") == 0
        if dataset_written:
            write_derived_demand(output_dir / input_paths["demand"].name, demand_result)
            for name in ("network", "odlayer"):
                shutil.copyfile(working_paths[name], output_dir / input_paths[name].name)

        report.write_csv(output_dir / "demand_qa.csv", "demand")
        report.write_csv(output_dir / "network_qa.csv", "network")
        report.write_csv(output_dir / "odlayer_qa.csv", "odlayer")
        write_review_logs(report, output_dir)

        output_names = [
            input_paths[name].name for name in ("demand", "network", "odlayer")
        ] if dataset_written else []
        output_names.extend([
            "demand_qa.csv",
            "network_qa.csv",
            "odlayer_qa.csv",
            "review_log.csv",
            "review_decisions_template.csv",
            "preprocessing_summary.json",
        ])
        summary = {
            "inputs": input_metadata,
            "policy": {
                "source_files_modified": False,
                "records_automatically_deleted": 0,
                "short_trips_removed": 0,
                "duplicate_rows_removed": 0,
                "duplicate_ids_removed": 0,
                "coordinate_snapping_applied": False,
                "derived_dataset_written": dataset_written,
                "reviewed_corrections_applied": len(applied_issues),
            },
            "counts": {
                "demand_rows": demand_result["data_rows"],
                "demand_rows_with_blocking_issues": demand_result["blocking_rows"],
                **network_counts,
                **od_counts,
                "errors": report.count("ERROR"),
                "warnings": report.count("WARNING"),
                "information": report.count("INFO"),
            },
            "outputs": output_names,
        }
        with (output_dir / "preprocessing_summary.json").open("w", encoding="utf-8") as summary_file:
            json.dump(summary, summary_file, ensure_ascii=False, indent=2)
            summary_file.write("\n")

    print(f"Preprocessing complete: {output_dir}")
    print(
        f"Demand: {demand_result['data_rows']} records retained; "
        f"{report.count('ERROR', 'demand')} error(s), {report.count('WARNING', 'demand')} warning(s)."
    )
    print(f"All inputs: {report.count('ERROR')} error(s); {report.count('WARNING')} warning(s).")
    if dataset_written:
        print(f"Derived dataset: {', '.join(input_paths[name].name for name in ('demand', 'network', 'odlayer'))}")
    else:
        print("No derived dataset was written because validation errors remain. QA and review logs were retained.")
    print(f"Review files: {output_dir / 'review_log.csv'} and {output_dir / 'review_decisions_template.csv'}")
    return 1 if report.count("ERROR") else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    input_paths, output_dir, decisions_path = _resolve_input_paths(args)
    return run_preprocessing(input_paths, output_dir, decisions_path)


if __name__ == "__main__":
    sys.exit(main())
