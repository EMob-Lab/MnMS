# MnMS dataset preprocessing

This utility checks and prepares MnMS demand, network, and origin–destination (OD) layer inputs. The command-line workflow is in `preprocess_dataset.py`; reusable parsing, validation, and report functions are in `preprocessing.py`; central schema metadata is in `schemas.py`. Run the CLI for each dataset directory; there is no dataset-specific copy of the validation logic to maintain.

The process is non-destructive: source files are never edited and records are not automatically removed. It reports structural issues and provides review logs so that domain experts can decide whether a future derived copy needs correction or exclusion.

## How the three Python files work together

1. **`schemas.py` centralizes validation metadata.** It identifies required fields, recognized optional fields, deprecated fields, and known JSON properties. Unknown properties are classified without automatic renaming or inferred integration.
2. **`preprocessing.py` performs the checks.** It validates the demand CSV, network JSON, OD-layer JSON, recognized optional fields, forced paths, and cross-file references.
3. **`preprocess_dataset.py` is the command-line entry point.** It resolves input and output paths, runs the checks, and writes reports and the optional simulation-demand copy.

## Validation categories

Each property is classified into one of these categories:

- **Required**: expected by MnMS and necessary for a valid or complete structure.
- **Recognized optional**: known by MnMS and validated with its expected type or format.
- **Deprecated**: still detected for compatibility, but no longer the recommended format.
- **Unknown**: not recognized by the current MnMS integration. It produces a warning and is retained for review. The tool does not guess misspellings or rename the property.

Mandatory demand-column order is not currently enforced as an error. The recommended future derived-copy order is:

```text
ID;DEPARTURE;ORIGIN;DESTINATION
```

## Demand CSV validation

The mandatory columns are:

- `ID`
- `DEPARTURE`
- `ORIGIN`
- `DESTINATION`

The loader also recognizes these optional columns:

- `MOBILITY SERVICES`
- `MOBILITY SERVICES GRAPH`
- `PATH_NODES`
- `PATH_LINKS`
- `CHOSEN SERVICES`
- deprecated `PATH`

The `PATH_NODES`, `PATH_LINKS`, and `CHOSEN SERVICES` columns must be provided together. If a forced path is active:

- `PATH_NODES` and `PATH_LINKS` must be compatible;
- the number of nodes must equal the number of links plus one;
- `CHOSEN SERVICES` must use `service:value` entries separated by spaces.

Unknown columns are reported as warnings. They remain in the normalized copy and are not deleted or renamed. A duplicate or malformed recognized optional value is validated according to its known format.

## Network JSON validation

The network validator currently checks:

- required `ROADS` blocks: `NODES`, `SECTIONS`, `STOPS`, and `ZONES`;
- node identifiers and finite two-dimensional positions;
- section endpoints, finite lengths, and negative or zero lengths;
- stop references, absolute positions, and relative positions in `[0, 1]`;
- zone identifiers and section references;
- optional `LAYERS` and `TRANSIT` structures;
- public-transport line IDs, stops, section groups, timetables, and bidirectional flags;
- transit-link IDs, endpoints, lengths, and costs;
- unknown properties at the root, roads, node, section, stop, zone, layer, line, and transit-link levels.

`LAYERS` is expected as a list. In a monomodal scenario it may be empty or absent depending on the dataset format. Unknown properties are warnings, not assumed field-name corrections.

## OD-layer validation

The OD-layer validator requires:

- `ORIGINS` as an object;
- `DESTINATIONS` as an object;
- exactly two finite coordinates for every origin and destination;
- no duplicate JSON keys in the OD file;
- unknown OD properties reported as warnings.

The cross-file validator compares demand identifiers and coordinates with the network and OD layer:

- node or OD identifiers referenced by the demand must exist;
- mixed coordinate/node formats are reported;
- coordinate positions outside the network node bounds are reported as warnings;
- no coordinate snapping or point correction is performed.

## Match failures and replanning events

The input preprocessor does not treat simulation output events as invalid input data:

- `MATCH_FAILURE` records;
- `INTERRUPTION` records;
- `DEADEND` states;
- rerouting and replanning events;
- missing alternatives or service failures;

must be retained and analyzed as research outcomes. They are not removed by preprocessing. Support for a dedicated postprocessing event summary remains a separate future feature.

## Non-destructive behavior

The utility never edits source files. It may create:

- a normalized demand copy;
- a sorted simulation-demand copy when explicitly requested;
- quality reports;
- a consolidated review log;
- a blank human-decision template;
- a summary with source checksums.

It does not remove rows, deduplicate IDs, rename fields, snap coordinates, reorder source data, or apply entries from the decision template. Future derived-copy correction will be a separate validated workflow.

## Python environment

Python 3.10 or later is required. A virtual environment is recommended but not mandatory for the preprocessing command.

Create and set up `.venv` from the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install --group dev --editable .
```

The test command requires `pytest` and `pytest-cov`. The `dev` dependency group installs them. If no virtual environment is used, run with another Python 3.10+ interpreter that has the test dependencies installed.

## Run the preprocessing

Run from the repository root:

```bash
.venv/bin/python script/preprocessing/preprocess_dataset.py --input-dir /path/to/dataset
```

Custom filenames can be supplied:

```bash
.venv/bin/python script/preprocessing/preprocess_dataset.py \
  --input-dir /path/to/dataset \
  --demand-file trips.csv \
  --network-file mobility_network.json \
  --odlayer-file od_layer.json \
  --write-simulation-demand
```

Explicit file paths are also supported with `--demand`, `--network`, `--odlayer`, and `--output-dir`. Use `--help` to show all options.

### Lyon63V example

```bash
.venv/bin/python script/preprocessing/preprocess_dataset.py \
  --input-dir examples/Lyon63V/INPUTS \
  --demand-file demand-Lyon63V-coords.csv \
  --network-file network-Lyon63V.json \
  --odlayer-file odlayer-Lyon63V.json \
  --output-dir examples/Lyon63V/PREPROCESSED \
  --write-simulation-demand
```

Run the preprocessing tests:

```bash
.venv/bin/python -m pytest -q --no-cov tests/preprocessing/test_preprocess_lyon63v.py
```

## Output files

By default, reports are written to `<dataset directory>/PREPROCESSED` or to `--output-dir`:

- `demand_normalized.csv`: retained demand records with limited whitespace normalization;
- `demand_qa.csv`: demand validation findings;
- `network_qa.csv`: network validation findings;
- `odlayer_qa.csv`: OD-layer validation findings;
- `review_log.csv`: unified findings with severity, code, location, and guidance;
- `review_decisions_template.csv`: blank human-review decision table;
- `preprocessing_summary.json`: input hashes, counts, status, and produced files;
- `demand_for_simulation.csv`: optional departure-sorted demand export.

## Scope and limitations

- The utility validates structural and recognized properties; it does not verify every domain rule or every schema variant.
- CRS, units, and geometric plausibility may require dataset-specific metadata.
- Unknown properties produce warnings but are not integrated into MnMS automatically.
- Simulation `MATCH_FAILURE`, interruption, `DEADEND`, rerouting, and replanning events must remain as research outcomes.
- A derived-copy correction workflow is not implemented yet.
- The current suite covers synthetic edge cases and Lyon63V integration. A second independent dataset is still recommended for generalization.

See [REMAINING_TESTS.md](../../tests/preprocessing/REMAINING_TESTS.md) for validation tasks that remain open.
