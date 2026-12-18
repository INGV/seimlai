<p align="center">
  <img src="Interface/frontend/public/assets/seimlai-logo_2.png" alt="SeiMLAI logo" width="600">
</p>

# SeiMLAI: SEIsmic catalog for Machine Learning And Imaging

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22897626.svg)](https://doi.org/10.5281/zenodo.22897626)

**SeiMLAI** (SEIsmic catalog for Machine Learning And Imaging) is a modular Python workflow for building high-resolution seismic catalogs from continuous waveform data. It integrates waveform acquisition, machine-learning-based P- and S-wave picking, phase association, quality control and visualization, absolute earthquake location, cross-correlation, and double-difference relative relocation into a single configurable and reproducible processing pipeline.
SeiMLAI builds on established seismological tools, including SeisBench for deep-learning phase picking, **GaMMA** for phase association, **PyGMT** for visualization, **HypoEllipse** for absolute location, and **HypoDD** for relative relocation. Location procedures are containerized with **Docker** to improve portability and reproducibility across computing environments.
The workflow can be run end-to-end from the command line or individual modules can be imported into Python applications, notebooks, and custom processing pipelines.

The product package includes the existing Seisbench (Woollam et al., 2022) and PyGMT (Tian et al., 2026) libraries for seismic data analysis using machine learning and for the preliminary visualization of the resulting catalog, respectively.

This repository can be used in three ways:

1. [Open the web interface](#web-interface-quickstart) to configure and run the workflow in your browser.
2. Run the seismic processing workflow from the command line.
3. Import `seimlai/` from Python code when developing new tools, notebooks, or tests.

<a id="command-line-quickstart"></a>

## Installation & quickstart

Install Conda, then open a terminal in the folder containing `main.py`.
Create or update the environment and activate it.

```bash
conda env update -f environment.yml
conda activate catalog
```

### Try live monitoring

```bash
python main.py realtime --gamma-only
```

This command fetches recent waveforms from INGV for the area in `user_configuration/config.yaml`
and produces preliminary GaMMA locations. The bundled configuration selects Norcia.
The first run may download the PhaseNet model. Allow a few minutes for data to
arrive, and press **Ctrl+C** to stop monitoring.

Look in `case_studies/<case>/output/realtime/<session>/`. In `acquisition.json`,
check that the channels' `last_sample` timestamps advance. `catalog.csv` fills in
when GaMMA finds qualifying events. You can also view the session on the [web map](#web-interface-quickstart).

## Main CLI Commands

Run these commands from the repository root with `catalog` active. Start Docker
before running stages that use HypoEllipse or HypoDD.

| Command | What it does |
| --- | --- |
| `python main.py` | Run the full workflow. |
| `python main.py realtime --gamma-only` | Monitor INGV waveforms and publish preliminary locations. |
| `python main.py replay --help` | See the options for [replaying a local archive](#replay-a-local-archive). |
| `python main.py continue` | Continue from absolute location, stages `04` to `05`. |
| `python main.py 02` | Run the phase-picking stage. |
| `python main.py absolute-location` | Prepare, run, and filter the HypoEllipse location. |
| `python main.py relative-relocation` | Prepare and run the HypoDD relocation. |
| `python main.py --from 02` | Run from stage `02` through the end. |
| `python main.py --only 04 05` | Run only the selected stage IDs. |
| `python main.py gamma-analysis` | Run optional GaMMA picking/association analysis. |
| `python main.py plot-catalog` | Run optional catalog plotting. |
| `python main.py threshold-analysis` | Run optional threshold comparison plots. |
| `python main.py --help` | List the available commands and options. |

Use `--config PATH` to select a case's YAML. The CLI is also available as
`python -m seimlai.main` or, after installing the Python package, as `seismic-workflow`.

<a id="independent-web-interface-react--fastapi"></a>

## Web interface quickstart

Complete the [Conda setup](#installation--quickstart) once. Then open two terminals
in the repository root. The environment includes Node.js, npm, and the backend dependencies.

### Terminal 1 · Backend

```bash
./open-seimlai backend
```

Wait for the backend to report that it is listening on port 8000.

### Terminal 2 · Frontend

```bash
conda run -n catalog --no-capture-output ./open-seimlai frontend
```

On first launch, the frontend installs its dependencies and opens your browser.
Select **Open workspace**. For live or replay results, load the matching case
under **Case studies**, then open **Live map** and pick the session in the catalog menu.
Open the homepage directly if needed. [Local workspace](http://127.0.0.1:5173/)

Keep both terminals open while you use the interface. Press **Ctrl+C** in
each terminal to stop it. If port 8000 or 5173 is busy, stop the service
using that port and rerun the corresponding launcher command.

### Web interface file layout

| Path | Responsibility |
| --- | --- |
| `open-seimlai` | Starts the backend or frontend from the repository directory. |
| `Interface/frontend/src/main.tsx` | Routes between the homepage and workspace. |
| `Interface/frontend/src/Landing.tsx`, `Landing.css` | Homepage content and animation. |
| `Interface/frontend/src/Workspace.tsx` | Pipeline controls, configuration, and live progress. |
| `Interface/frontend/src/SeismicMap.tsx` | Cesium catalog viewer and geographic selection. |
| `Interface/frontend/src/api.ts` | HTTP client and shared frontend data types. |
| `Interface/frontend/vite.config.ts` | Frontend development server and API/WebSocket proxy. |
| `Interface/backend/app.py` | FastAPI endpoints and optional built-frontend serving. |
| `Interface/backend/services/` | Shared configuration, pipeline, and catalog services. |

For a built frontend served directly by FastAPI, run `npm ci` and `npm run build`
in `Interface/frontend/`, then start the backend and open **http://127.0.0.1:8000/**.
Rebuild after frontend changes when using this alternative. The two-terminal
startup above serves frontend changes immediately.

The workspace includes the five processing stages, continuation/selection and
utilities, case-study selection, all configuration sections, geographic bounds
selection, editable/uploadable HypoEllipse and HypoDD templates, live logs and
a Cesium 3D map. Catalog selection and camera state stay in the browser.
Configuration and model-file writes detect stale edits; model files retain a
`.bak` copy. Configuration saves retain the existing YAML comments and
case-study snapshots through the original configuration service.

**Execution model:** one trusted machine workspace, one pipeline, one API
process/worker. Browsers intentionally share the saved configuration, active
case study and execution state. This is not an isolated multiuser job system.
The API defaults to loopback and has no authentication; remote deployment needs
an authenticated HTTPS reverse proxy with WebSocket forwarding and preserved
Host/Origin, before exposing the API beyond the machine. Keep a single worker.
The scientific services live in `Interface/backend/services/`; the scientific
processing workflow remains available through the CLI.

**3D depth reference:** event height is `offset_m - depth_km * 1000`, without
vertical exaggeration. The map starts with a zero offset, treats the ellipsoid
as the surface and provides a datum offset control. Catalog depth and station
elevation datums must be checked before interpreting vertical alignment;
no geoid conversion or topographic terrain is provided. Globe transparency and
underground camera navigation expose the hypocenters. Basemaps require network
access; the default viewer does not require a Cesium ion account or token.
The home animation is explicitly illustrative and is separate from live data.

API contract checks (using the scientific environment with `httpx` installed):

```bash
python -m unittest discover -s tests -v
```

These checks use temporary configuration/workspace files and mocked job starts;
they never download waveforms or execute the scientific pipeline.

## Numbered Workflow Stages

| ID | Command | What it does |
| --- | --- | --- |
| `01` | `download` | Download data. |
| `02` | `phase-picking` | Phase picking with the configured deep-learning model available on Seisbench. |
| `03` | `association` | Phase association and raw catalog building with GaMMA. |
| `04` | `absolute-location` | Prepare input, run HypoEllipse, and filter its locations. |
| `05` | `relative-relocation` | Prepare input, generate cross-correlation differential times, and run HypoDD. |

## Replay a local archive

Replay uses waveforms and station metadata from a local archive. The example uses
the bundled Norcia configuration. If you need the archive for the UTC interval
below, run `python main.py download` first. To use an existing archive at a
different location, pass `--archive PATH`.

```bash
python main.py replay \
  --start 2016-10-29T06:00:00Z --end 2016-10-29T07:00:00Z \
  --gamma-only --speed 0
```

Find the session under `case_studies/<case>/output/replay/`. To include HypoEllipse,
start Docker, make the configured HypoEllipse image available, and remove `--gamma-only`.

`--speed 0` processes the archive without pacing. By default, replay runs at 1×
with five minutes of warmup and a modeled one-second delivery cadence.
`--profile disrupted` delays a deterministic
subset of stations by 20 or 45 seconds and cuts another subset for 90 seconds
starting 15 minutes into the evaluation. Use `--cpu` for a CPU-only picking check.

The optional YAML section below sets processing intervals for replay and realtime.

```yaml
streaming:
  picking_step_seconds: 10
  association_interval_seconds: 30
  association_lookback_seconds: 180
  late_data_seconds: 60
```

The replay writes `manifest.yaml`, `state.sqlite`, and `catalog.csv` in
the session directory. To resume an interrupted session, repeat its original
arguments with `--resume --session PATH`, using the existing session directory.
SQLite retains the pick arrivals, event revisions, and each HypoEllipse job
status. Each localizer job also keeps
its input, output, and logs in the session's `hypoellipse/` directory.
The catalog promotes current HypoEllipse solutions that meet the study's
`dd.max_gap` and `dd.max_rms` limits. Rejected solutions remain in the job history.
The waveform archive is read-only during replay.

## Realtime FDSN monitoring and HypoDD

For live monitoring with HypoEllipse, start Docker and make the configured
HypoEllipse image available, then run the following command.

```bash
python main.py realtime
```

The realtime command discovers active three-component streams through
INGV FDSN and polls for waveform data. It shares the picker and location
stages with replay and creates a separate session under `output/realtime/`.
Set `--fdsn` for another FDSN provider or `--inventory` to use a verified
StationXML file. The default `--acquisition-lag-seconds 120` is a starting point
for INGV polling. Adjust it using per-channel sample ages in
`acquisition.json`. The timing set by `streaming.late_data_seconds` controls
how long individual windows can recover missing data after that holdback.

The session preserves received MiniSEED in `waveforms/` and can recover its
recent samples and SQLite checkpoint with `--resume --session PATH`. Use
`--end UTC` for a bounded run. Historical waveform availability varies by
station, network, and provider. Use the acquisition status to confirm recent
coverage before interpreting the event catalog.

The map lists replay and realtime sessions from the active case's output.
Select a session to see updated locations and their revision numbers.

To include HypoDD, set `hypodd.relocation.idat` to `2` in the YAML used for the
session, then add `--hypodd` to `realtime` or `replay`.

```bash
python main.py realtime --hypodd
```

HypoDD relocates groups of stable HypoEllipse locations in a background process.
It uses catalog differential times and requires nearby events with enough shared
station and phase readings. Job inputs and output remain under the session's
`hypodd/` directory. Only results for
the current revisions of every input event can update the session catalog.
To run HypoDD on an existing session, use its directory after stopping the session.
The session's saved configuration must use `hypodd.relocation.idat: 2`.

```bash
python -m seimlai.streaming.relocation path/to/session
```

## HypoDD Docker Image


The HypoDD stage compiles `ph2dt` and `hypoDD` automatically from the official
`V2.1b` source. The value under `hypodd.docker_image` is used as the prefix for
content-addressed local image tags; it is not necessary to build the image by
hand.

The compilation uses the editable templates in `user_configuration/hypodd/`.
Effective copies are written to the case-specific
`hypodd/input&output` directory, so a run never modifies the templates tracked
by Git.

Array dimensions are selected under `hypodd.dimensions` in `user_configuration/config.yaml`:

```yaml
hypodd:
  dimensions:
    mode: auto
    maxeve0: 2
    maxlay: 50
    maxcl: 200
```

In `auto` mode, event, station, phase, and observation dimensions are calculated
from the input and generated files with 10% headroom. `MAXEVE0`, `MAXLAY`, and
`MAXCL` come from `user_configuration/config.yaml`. In `manual` mode, edit the `MANUAL` blocks in
both templates; the workflow activates those blocks and rejects statically
undersized values before compilation.

Compilation runs in two phases: `ph2dt` is built and run first, then `dt.ct` is
counted before `hypoDD` is built. Images are reused when the source version and
rendered include content have already been compiled. Runtime files are retained
in `hypodd/input&output`, while logs and final relocation files are written to
`hypodd/output`.

## Catalog Output Layout

Each catalog stores downloaded data in `archive/` and workflow results in
`output/`. A run is identified by both picking thresholds, for example
`output/threshold_p0.8_s0.8/`.

```text
archive/
  inventory/  waveforms/  stations.csv  download_log.txt
output/
  threshold_comparison/
  threshold_p<P>_s<S>/
    output_picks_<P>/
    output_catalog_<P>/
      gamma/
      hypoellipse/<dates>/
        input/
        output/
      hypodd/<dates>/
        input/
        output/
        ph2dt/
          input/
          output/
```

`threshold_comparison/` contains reports that aggregate multiple threshold
runs. For both HypoEllipse and HypoDD, data is organized under a subfolder named
after the configured dates (e.g. `2016-10-29_2016-10-31`), containing separated
`input/` and `output/` folders (plus `ph2dt/` for HypoDD). This ensures that
changing the analysis dates creates a separate folder without overwriting existing data.

## Repository Layout

| Path | Purpose |
| --- | --- |
| `main.py` | Compatibility wrapper for the package CLI. |
| `user_configuration/config.yaml` | User settings only. No calculations happen here. |
| `environment.yml` | Conda environment definition. |
| `user_configuration/` | Editable HypoEllipse models/configuration and HypoDD templates/Dockerfile. |
| `seimlai/` | Importable workflow implementation. |
| `tests/` | Smoke tests for runtime context and derived settings. |

## Using The Python Library

The `seimlai/` package exists so Python code can reuse workflow stages without copying script logic.

Run a single stage from Python:

```python
from seimlai.context import build_context
from seimlai.phase_picking import run_phase_picking

ctx = build_context("user_configuration/config.yaml")
run_phase_picking(ctx)
```

Run another stage:

```python
from seimlai.context import build_context
from seimlai.association import run_association

ctx = build_context("user_configuration/config.yaml")
run_association(ctx)
```

This is useful for notebooks, tests, new scripts, or a future interface around the same processing code.

## Inside `seimlai/`

| Module | Purpose |
| --- | --- |
| `main.py` | Main CLI orchestrator for the whole workflow. |
| `context.py` | Loads `user_configuration/config.yaml`, validates settings, builds derived paths/settings, and lazily creates heavy objects such as models, devices, transformers, and FDSN clients. |
| `download.py` | Implementation for waveform/station download. |
| `phase_picking.py` | Implementation for deep-learning models to phase picking. |
| `association.py` | Implementation for GaMMA association and raw catalog generation. |
| `absolute_location_prep.py` | Implementation for HypoEllipse/Hypo71 preparation files. |
| `hypoellipse_check.py` | Runs HypoEllipse with Docker using generated input files. |
| `location_filtering.py` | Parses HypoEllipse output and filters location results. |
| `relative_relocation.py` | Generates HypoDD input files. |
| `cc_dd.py` | Pipeline entrypoint for cross-correlation differential-time generation. |
| `hypodd.py` | Runs `ph2dt` and `hypoDD` through Docker. |
| `analysis.py` | Optional GaMMA result analysis. |
| `plotting.py` | Optional catalog plotting. |
| `threshold_analysis.py` | Optional threshold comparison analysis. |

## Understanding `user_configuration/config.yaml`

Choose the processing mode with `main.py`. The YAML specifies the case study,
geographic area, stations, and processing settings.

| File | When to use it |
| --- | --- |
| `user_configuration/config.yaml` | Default file for terminal commands. The web interface updates it when you save or load a case in the default workspace. |
| `case_studies/<case>/user_configuration/config.yaml` | Saved settings for one case. Pass this path with `--config` to run that case from the terminal. |
| `case_studies/<case>/.seimlai-config.yaml` | Copy used by the web interface when the case's `user_configuration/config.yaml` is missing. |
| `output/<realtime or replay>/<session>/settings/config.yaml` | Effective configuration saved under the case for each realtime or replay session. |

For example, start live monitoring with the settings of a saved case called `my-case`.

```bash
python main.py realtime --config case_studies/my-case/user_configuration/config.yaml --gamma-only
```

| Section | Controls |
| --- | --- |
| `case_study` | Case name, optional external input archive via `personal_folder`, and whether to run batch downloads. Results are saved under `case_studies/<case>/output/` by default. |
| `geography` | Latitude/longitude bounds for download and association. |
| `dates` | Date range for the batch workflow. Replay and realtime take `--start` and `--end` from the command line. |
| `stations` | Network, channel, and station filters. For realtime, select a provider with `--fdsn`. |
| `streaming` | Optional processing intervals and late-data handling for replay and realtime. |
| `model` | Neural-network choice, pretrained/custom model options, batch size, and pick thresholds. |
| `phase_picking` | Runtime controls for `phase_picking.py`, such as worker counts. |
| `gamma` | GaMMA association bounds, velocity settings, DBSCAN, eikonal, and filtering parameters. |
| `analysis` | Analysis log filename. |
| `plotting` | GMT/PyGMT plotting settings. |
| `hypoellipse` | Minimum P/S picks for HypoEllipse preparation, plus velocity model and parameter file paths. |
| `hypoellipse_check` | Docker image and startup timeout for `hypoellipse_check.py`. |
| `dd` | Filters for differential relocation input generation. |
| `hypodd` | Docker image prefix, automatic/manual array dimensions, `ph2dt` parameters, relocation controls, and the 1D velocity model. |
| `cc_dd` | Cross-correlation settings for `cc_dd.py`, including workers, channels, and CC thresholds. |
| `threshold_analysis` | Threshold map and plotting DPI for `threshold_analysis.py`. |

## Software and references

SeiMLAI builds on the following open-source software and methods. Please cite
the relevant publications when using this workflow.

## References

SeiMLAI relies on the following open-source software and methods. Please cite
the relevant publications when using this workflow.

- **SeisBench** — Woollam, J., Münchmeyer, J., Tilmann, F., et al. (2022).
  *SeisBench—A toolbox for machine learning in seismology*. Seismological
  Research Letters, 93(3), 1695–1709.
  [https://doi.org/10.1785/0220210324](https://doi.org/10.1785/0220210324)

- **PyGMT** — Tian, D., Fröhlich, Y., Leong, W. J., et al. (2026).
  *PyGMT: Bridging Python and the Generic Mapping Tools for geospatial
  visualization and analysis*. Geochemistry, Geophysics, Geosystems, 27,
  e2026GC013105.
  [https://doi.org/10.1029/2026GC013105](https://doi.org/10.1029/2026GC013105)

- **PhaseNet** — Zhu, W., & Beroza, G. C. (2019). *PhaseNet: A
  deep-neural-network-based seismic arrival-time picking method*.
  Geophysical Journal International, 216(1), 261–273.
  [https://doi.org/10.1093/gji/ggy423](https://doi.org/10.1093/gji/ggy423)

- **GaMMA** — Zhu, W., McBrearty, I. W., Mousavi, S. M., Ellsworth, W. L.,
  & Beroza, G. C. (2022). *Earthquake phase association using a Bayesian
  Gaussian Mixture Model*. Journal of Geophysical Research: Solid Earth, 127,
  e2021JB023249.
  [https://doi.org/10.1029/2021JB023249](https://doi.org/10.1029/2021JB023249)

- **EQTransformer** — Mousavi, S. M., Ellsworth, W. L., Zhu, W., Chuang,
  L. Y., & Beroza, G. C. (2020). *Earthquake transformer—An attentive
  deep-learning model for simultaneous earthquake detection and phase
  picking*. Nature Communications, 11, 3952.
  [https://doi.org/10.1038/s41467-020-17591-w](https://doi.org/10.1038/s41467-020-17591-w)

- **HYPOELLIPSE** — Lahr, J. C. (1989). *HYPOELLIPSE/version 2.0: A computer
  program for determining local earthquake hypocentral parameters, magnitude,
  and first-motion pattern*. U.S. Geological Survey Open-File Report 89-116.
  [https://doi.org/10.3133/ofr89116](https://doi.org/10.3133/ofr89116).
  Software implementation: [INGV/hypoellipse](https://github.com/INGV/hypoellipse).

- **Docker** — Merkel, D. (2014). *Docker: Lightweight Linux containers for
  consistent development and deployment*. Linux Journal, 239, 2.

- **hypoDD** — Waldhauser, F., & Ellsworth, W. L. (2000). *A double-difference
  earthquake location algorithm: Method and application to the Northern Hayward
  Fault, California*. Bulletin of the Seismological Society of America, 90(6),
  1353–1368.
  [https://doi.org/10.1785/0120000006](https://doi.org/10.1785/0120000006)

  Waldhauser, F. (2001). *hypoDD—A program to compute double-difference
  hypocenter locations*. U.S. Geological Survey Open-File Report 01-113.
  [Software repository](https://github.com/fwaldhauser/HypoDD).

## Citation

If you use **SeiMLAI** in your research, please cite:

> Fonzetti R., Crocetta A., and Bailo D., (year)
> National Institute of Geophysics and Volcanology (INGV), Rome, Italy
> *SeiMLAI: SEIsmic catalog for Machine Learning And Imaging*. **Under review at Applied Computing and Geosciences** (Submission ID: ACAGS-D-26-00330)

## License

This work is licensed under the [GNU Affero General Public License v3.0](LICENSE), unless otherwise stated.

Individual software packages, data services, waveform data, station metadata and external images remain subject to their respective licenses and terms of use.

## Contacts

**Corresponding author:** [Rossella Fonzetti]  
[National Institute of Geophysics and Volcanology (INGV), Rome, Italy][rossella.fonzetti@ingv.it](mailto:rossella.fonzetti@ingv.it)

**Co-author:** [Alessandro Crocetta]
[National Institute of Geophysics and Volcanology (INGV), Rome, Italy]
[alessandro.crocetta@ingv.it](mailto:alessandro.crocetta@ingv.it)

**Co-author:** [Daniele Bailo]
[National Institute of Geophysics and Volcanology (INGV), Rome, Italy]
[daniele.bailo@ingv.it](mailto:daniele.bailo@ingv.it)


For questions, bug reports, please contact the Co-author [Alessandro Crocetta].
For collaborations related to SeiMLAI contact the Corresponding author [Rossella Fonzetti].
