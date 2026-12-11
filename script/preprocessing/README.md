# MnMS dataset preprocessing

This utility checks and prepares MnMS demand, network, and origin–destination (OD) layer inputs. The command-line workflow is in `preprocess_dataset.py`; reusable parsing, validation, and report functions are in `preprocessing.py`; approved review corrections are handled by `review_decisions.py`; declarations and generic validator dispatch are in `schemas/` and `schemas.py`.

The process is non-destructive: source files are never edited and records are not automatically removed. A complete derived dataset is written only if no errors remain. Warnings are retained in the logs and do not prevent output.

## How the Python modules work together

1. **The declarations under `schemas/` are the validation source of truth.** The demand declaration provides required/optional/deprecated properties, roles, validator IDs, constraints, and output column order. The network and OD declarations are JSON Schema Draft 2020-12 documents. `schemas.py` loads them and dispatches their generic validators.
2. **`preprocessing.py` performs the checks.** It validates the demand CSV, network JSON, OD-layer JSON, recognized optional fields, forced paths, and cross-file references.
3. **`review_decisions.py` applies reviewed corrections.** Explicitly approved corrections are made only to temporary copies and the full validation is rerun before export.
4. **`preprocess_dataset.py` is the command-line entry point.** It resolves input and output paths, runs the checks, and writes reports plus a complete derived dataset when validation succeeds.

## Validation categories

Each property is classified into one of these categories:

- **Required**: expected by MnMS and necessary for a valid or complete structure.
- **Recognized optional**: known by MnMS and validated with its expected type or format.
- **Deprecated**: still detected for compatibility, but no longer the recommended format.
- **Unknown**: not recognized by the current MnMS integration. It produces a warning and is retained for review. The tool does not guess misspellings or rename the property.

Demand column order is not an error. The derived CSV places schema-known columns in the declared `columnOrder`, then retains unknown columns at the end in their original relative order:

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

Unknown columns are reported as warnings. They remain in the derived CSV and are not deleted or renamed. Known values are validated using the `validation` IDs in `demand.schema.json`; group/relationship rules such as forced-path constraints are declared there too. To add a known column with an already supported validation ID, update the schema declaration and its order. A genuinely new validation behavior requires adding a reusable validator implementation.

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

The utility never edits source files. If all three inputs pass without errors, it creates:

- a demand CSV with known columns in declared order, unknown columns retained at the end, and rows stably sorted by departure;
- copies of the network and OD-layer JSON (or reviewed corrections applied to derived copies);
- quality reports;
- a consolidated review log;
- a review-decision template;
- a summary with source checksums.

Demand cell contents are preserved exactly unless a human-approved correction is explicitly applied. Unknown columns/properties are not guessed or renamed. Rows, columns, JSON keys, network objects, and identifiers are not automatically removed. Any remaining error blocks all three derived dataset files, but QA and review logs are still written.

Corrections are applied only to temporary copies and revalidated before export. To use the blank template, review an issue, set `decision` to `CORRECT`, provide the corrected value, reviewer, validator, and rationale, then rerun with `--decisions-file`. CSV corrections use literal cell text. JSON `corrected_value` must be a JSON literal (for example, `"node-1"`, `12`, or `[1.0, 2.0]`). Unsupported or unvalidated decisions do not produce a dataset.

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
  --odlayer-file od_layer.json
```

Explicit file paths are also supported with `--demand`, `--network`, `--odlayer`, and `--output-dir`. Add `--decisions-file /path/to/review_decisions.csv` to apply validated corrections to derived copies. Use `--help` to show all options.

Runs using `--input-dir` write into a unique timestamped subdirectory under `PREPROCESSED/`. An explicit output directory must be empty or not yet exist; existing output contents are never overwritten.

### Lyon63V example

```bash
.venv/bin/python script/preprocessing/preprocess_dataset.py \
  --input-dir examples/Lyon63V/INPUTS \
  --demand-file demand-Lyon63V-coords.csv \
  --network-file network-Lyon63V.json \
  --odlayer-file odlayer-Lyon63V.json
```

Run the preprocessing tests:

```bash
.venv/bin/python -m pytest -q --no-cov tests/preprocessing/test_preprocess_lyon63v.py
```

The suite covers synthetic edge cases, Lyon63V integration, demand optional fields, JSON property classification, network/OD structure, and cross-file references.

## Output files

Reports are written to a unique run directory under `<dataset directory>/PREPROCESSED` or to `--output-dir`:

- the three derived input files, using their input basenames (only when no errors remain);
- `demand_qa.csv`: demand validation findings;
- `network_qa.csv`: network validation findings;
- `odlayer_qa.csv`: OD-layer validation findings;
- `review_log.csv`: unified findings with severity, code, location, and guidance;
- `review_decisions_template.csv`: blank human-review decision table;
- `preprocessing_summary.json`: input hashes, counts, whether a dataset was written, and produced files.

## Schema-based validation

The schema declarations and their `schemas.py` adapter separate:

- required properties;
- recognized optional properties;
- deprecated properties;
- unknown properties.

For the CSV demand file, recognized columns include `MOBILITY SERVICES`, `MOBILITY SERVICES GRAPH`, `PATH_NODES`, `PATH_LINKS`, `CHOSEN SERVICES`, and deprecated `PATH`. Unknown columns produce a warning and remain at the end of the derived CSV.

For network JSON, the JSON Schema validator checks required structure and declared types in `ROADS`, nodes, sections, stops, zones, layers, public-transport lines, and transit links. `LAYERS` and `TRANSIT` are optional at the root. Unknown JSON properties remain permitted by the schema and produce warnings; they are not renamed or removed.

For the OD-layer JSON, `ORIGINS` and `DESTINATIONS` are required; each value must contain exactly two numeric coordinates. JSON Schema validation is performed at runtime with the `jsonschema` package. The cross-file validator checks whether node or OD identifiers referenced in demand exist in the network/OD layer and reports coordinate positions outside network node bounds as warnings.

The order of mandatory and recognized optional columns is declared in `demand.schema.json`; the derived copy always uses that order. Rows are sorted by departure while preserving original cell text and stable order for equal departures.

## Recognized optional demand fields

The `PATH_NODES`, `PATH_LINKS`, and `CHOSEN SERVICES` fields must be provided together. A forced path requires compatible node/link lists and `CHOSEN SERVICES` entries in `service:value` format.

The preprocessor does not assume that an unknown field is misspelled or equivalent to a known field. It reports the unknown property only and leaves it unchanged for future integration or domain review.

## Scope and limitations

- The utility validates structural and recognized properties; it does not verify every domain rule or every schema variant.
- CRS, units, and geometric plausibility may require dataset-specific metadata.
- Unknown properties produce warnings but are not integrated into MnMS automatically.
- Simulation `MATCH_FAILURE`, interruption, `DEADEND`, rerouting, and replanning events must remain as research outcomes.
- Reviewed corrections are limited to individual existing CSV cells and JSON Pointer values; structural changes that cannot be represented as a single safe value must be fixed by the data owner and revalidated.
- The current suite covers synthetic edge cases and Lyon63V integration. A second independent dataset is still recommended for generalization.

See [REMAINING_TESTS.md](../../tests/preprocessing/REMAINING_TESTS.md) for validation tasks that remain open.

## Reference schemas and reference inputs

The directory `script/preprocessing/schemas/` contains machine-readable declarations for the supported demand CSV and JSON network/OD structures:

- `demand.schema.json`
- `network.schema.json`
- `odlayer.schema.json`

A minimal valid dataset is provided in `script/preprocessing/reference_inputs/`:

- `demand.csv`
- `network.json`
- `odlayer.json`

The reference files are canonical positive examples validated by the runtime schemas and tests. Tests also derive invalid network and OD variants from these fixtures. Unknown properties remain warnings and are not added to a recognized-property declaration until they are integrated into MnMS.
