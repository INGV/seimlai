import { lazy, Suspense, useEffect, useId, useRef, useState } from "react";
import {
  api,
  type Case,
  type ConfigEnvelope,
  type Configuration,
  type LiveState,
  type Value,
} from "./api";
import { Brand } from "./Landing";

const SeismicMap = lazy(() => import("./SeismicMap"));
const tabs = [
  ["runner", "▷", "Pipeline runner"],
  ["cases", "▱", "Case studies"],
  ["config", "⚙", "Configuration"],
  ["map", "◎", "Live map"],
  ["logs", "≡", "Full logs"],
] as const;
type Tab = (typeof tabs)[number][0];
const titles: Record<string, string> = {
  case_study: "Case study",
  geography: "Geographic bounds",
  dates: "Time window",
  stations: "Stations & providers",
  model: "Deep learning model",
  phase_picking: "Phase picking",
  streaming: "Replay and realtime timing",
  gamma: "GaMMA association",
  hypoellipse: "HypoEllipse",
  hypoellipse_check: "HypoEllipse runtime",
  dd: "Location filtering",
  hypodd: "HypoDD",
  cc_dd: "Cross-correlation",
  analysis: "Analysis",
  plotting: "Plotting",
  threshold_analysis: "Threshold analysis",
};
const pretty = (value: string) => value.replaceAll("_", " ");

// Based on user_configuration/config.yaml and the pipeline's parameter handling.
const configDescriptions: Partial<Record<string, string>> = {
  "case_study.name": "Name of the case study folder.",
  "case_study.personal_folder": "Optional input folder containing archive/ with waveforms, inventory and stations.csv. The workflow skips downloading when this is set.",
  "case_study.download_data": "Download waveform data for this case study.",
  "geography.minlatitude": "Southern latitude of the study area, in decimal degrees.",
  "geography.maxlatitude": "Northern latitude of the study area, in decimal degrees.",
  "geography.minlongitude": "Western longitude of the study area, in decimal degrees.",
  "geography.maxlongitude": "Eastern longitude of the study area, in decimal degrees.",
  "dates.starttime": "Start of the study time window in UTC (YYYY-MM-DD).",
  "dates.endtime": "End of the study time window in UTC (YYYY-MM-DD).",
  "stations.network": "Seismic network code. Use * to include all networks.",
  "stations.channel": "Comma-separated channel codes or patterns, such as BH?,HH?,EH?.",
  "stations.stations_list": "Station selection. Use * to include all stations.",
  "stations.fdsn_clients": "List of the FDSN data providers to query, such as IRIS and INGV.",
  "model.neural_network": "Phase-picking neural network available in SeisBench.",
  "model.model_type": "Pretrained model to load for the selected SeisBench network.",
  "model.custom_model_path": "Path to a custom PyTorch model (.pth). Leave blank to use the selected pretrained model.",
  "model.batch_size": "Number of waveform windows processed per batch during phase picking.",
  "model.p_threshold": "Probability threshold for accepting a P-wave pick.",
  "model.s_threshold": "Probability threshold for accepting an S-wave pick.",
  "phase_picking.num_workers_cpu_mps": "Number of multiprocessing workers for phase picking on CPU or Apple MPS.",
  "phase_picking.slurm_cpus_default": "Default CPU count for phase picking under Slurm.",
  "phase_picking.bandpass_freq_min": "Lower cutoff frequency of the phase-picking band-pass filter, in Hz.",
  "phase_picking.bandpass_freq_max": "Upper cutoff frequency of the phase-picking band-pass filter, in Hz.",
  "gamma.dims": "UTM coordinate dimensions used by GaMMA to search for events.",
  "gamma.use_dbscan": "Use DBSCAN to pre-cluster phase picks before GaMMA association.",
  "gamma.use_amplitude": "Include waveform amplitudes when associating phase picks.",
  "gamma.x_km": "Minimum and maximum UTM easting of the event search volume, in km.",
  "gamma.y_km": "Minimum and maximum UTM northing of the event search volume, in km.",
  "gamma.z_km": "Minimum and maximum depth of the event search volume, in km.",
  "gamma.velocity.p": "P-wave velocity for the GaMMA association model, in km/s.",
  "gamma.velocity.s": "S-wave velocity for the GaMMA association model, in km/s.",
  "gamma.method": "GaMMA association model. Use BGMM or GMM. The legacy value DBSCAN is treated as BGMM.",
  "gamma.dbscan_eps": "DBSCAN neighborhood radius for pre-clustering picks.",
  "gamma.dbscan_min_samples": "Minimum number of points in a DBSCAN neighborhood to form a cluster.",
  "gamma.eikonal.z": "Layer depths for the eikonal velocity model, in km.",
  "gamma.eikonal.p": "P-wave velocity for each eikonal layer, in km/s.",
  "gamma.eikonal.vp_vs_ratio": "Ratio used to derive S-wave velocities from P-wave velocities.",
  "gamma.eikonal.h": "Grid spacing for the eikonal travel-time calculation, in km.",
  "gamma.filtering.min_picks_per_eq": "Minimum total picks required to retain an associated event.",
  "gamma.filtering.min_p_picks_per_eq": "Minimum P-wave picks required to retain an associated event.",
  "gamma.filtering.min_s_picks_per_eq": "Minimum S-wave picks required to retain an associated event.",
  "gamma.filtering.max_sigma11": "Maximum travel-time residual variance (sigma11) allowed for an event.",
  "gamma.filtering.max_sigma22": "Maximum amplitude residual variance (sigma22) allowed for an event.",
  "gamma.filtering.max_sigma12": "Maximum absolute covariance (sigma12) between travel-time and amplitude residuals.",
  "analysis.log_filename": "Name of the picking analysis log written by gamma-analysis.",
  "plotting.gmt_library_path": "Path to the GMT library used for plotting.",
  "plotting.gmt_grid_path": "Path or GMT dataset name for the relief grid used in maps.",
  "plotting.region": "Map bounds in the order west, east, south, north, in decimal degrees.",
  "plotting.map_title": "Title displayed on the catalog map.",
  "hypoellipse.h71_min_p": "Minimum number of P-wave picks per event when preparing HypoEllipse input.",
  "hypoellipse.h71_min_s": "Minimum number of S-wave picks per event when preparing HypoEllipse input.",
  "hypoellipse_check.docker_image": "Docker image used to run HypoEllipse.",
  "hypoellipse_check.docker_start_timeout_seconds": "Maximum time to wait for Docker to start, in seconds.",
  "dd.max_gap": "Maximum azimuthal gap allowed when filtering locations, in degrees.",
  "dd.max_rms": "Maximum root-mean-square travel-time residual allowed when filtering locations.",
  "dd.max_erh": "Maximum horizontal location error allowed when filtering locations.",
  "dd.max_erz": "Maximum vertical location error allowed when filtering locations.",
  "hypodd.docker_image": "Docker image used to run HypoDD.",
  "hypodd.docker_start_timeout_seconds": "Maximum time to wait for Docker to start, in seconds.",
  "hypodd.dimensions.mode": "Use auto to generate dimensions for hypoDD.inc or manual to use the dimensions set in that file.",
  "hypodd.dimensions.maxeve0": "Maximum number of events for the HypoDD SVD solver in automatic dimensioning mode.",
  "hypodd.dimensions.maxlay": "Maximum number of velocity model layers in automatic dimensioning mode.",
  "hypodd.dimensions.maxcl": "Maximum number of clusters in automatic dimensioning mode.",
  "hypodd.ph2dt.min_weight": "Minimum pick weight for use by ph2dt.",
  "hypodd.ph2dt.max_dist_km": "Maximum distance from a station to the event pair, in km.",
  "hypodd.ph2dt.max_sep_km": "Maximum separation between paired events, in km.",
  "hypodd.ph2dt.max_neighbors": "Maximum number of neighboring events considered per event.",
  "hypodd.ph2dt.min_links": "Minimum number of shared observations for a strong link between events.",
  "hypodd.ph2dt.min_observations": "Minimum number of observations saved for an event pair.",
  "hypodd.ph2dt.max_observations": "Maximum number of observations saved for an event pair.",
  "hypodd.relocation.idat": "Type of differential data used for relocation. Use 1 for cross-correlation, 2 for catalog picks, or 3 for both. By inserting 2 you may avoid the usage of dt.cc files.",
  "hypodd.relocation.ipha": "Phases used for relocation. Use 1 for P, 2 for S, or 3 for both.",
  "hypodd.relocation.max_dist_km": "Maximum station distance used to select relocation data, in km.",
  "hypodd.relocation.obscc": "Minimum cross-correlation observations per event pair for clustering.",
  "hypodd.relocation.obsct": "Minimum catalog observations per event pair for clustering.",
  "hypodd.relocation.min_pair_station_dist": "Minimum station distance for event clustering (MINDIST in hypoDD.inp).",
  "hypodd.relocation.max_pair_station_dist": "Maximum station distance for event clustering (MAXDIST in hypoDD.inp).",
  "hypodd.relocation.max_gap": "Maximum azimuthal gap for event clustering (MAXGAP in hypoDD.inp).",
  "hypodd.relocation.istart": "Starting locations for relocation. Use 1 for the cluster centroid or 2 for catalog locations.",
  "hypodd.relocation.isolve": "Relocation solver. Use 1 for SVD or 2 for LSQR.",
  "hypodd.relocation.iaq": "HypoDD solution-control option (IAQ in hypoDD.inp).",
  "hypodd.relocation.cluster_id": "ID of the cluster to relocate. Use 0 to process all clusters.",
  "hypodd.relocation.iteration_sets": "One row per weighting stage in the order NITER, WTCCP, WTCCS, WRCC, WDCC, WTCTP, WTCTS, WRCT, WDCT, DAMP.",
  "hypodd.velocity_model.top_km": "Depth of the top of each velocity layer, in km.",
  "hypodd.velocity_model.vp_km_s": "P-wave velocity for each layer, in km/s, in the same order as the layer depths.",
  "hypodd.velocity_model.vp_vs_ratio": "P-to-S wave velocity ratio. Enter one value for all layers or a list with one value per layer.",
  "cc_dd.use_gpu": "Choose automatic GPU selection, require a GPU, or use the CPU.",
  "cc_dd.gpu_batch_size": "Number of waveform comparisons per GPU batch. Use auto to choose the size automatically.",
  "cc_dd.max_dist_km_cc": "Maximum separation between events selected for cross-correlation, in km.",
  "cc_dd.max_neighbors": "Maximum number of neighboring events considered for cross-correlation.",
  "cc_dd.min_common_picks_per_pair": "Minimum shared station and phase picks required to compare an event pair.",
  "cc_dd.min_readings_per_pair": "Minimum accepted cross-correlation readings required to save an event pair.",
  "cc_dd.cc_threshold": "Minimum correlation coefficient required to keep a reading.",
  "cc_dd.snr_threshold": "Minimum signal-to-noise ratio required to keep a reading.",
  "cc_dd.max_abs_dt_seconds": "Maximum absolute differential travel time accepted for a reading, in seconds.",
  "cc_dd.p_win_before": "Length of the P-wave correlation window before the pick, in seconds.",
  "cc_dd.p_win_after": "Length of the P-wave correlation window after the pick, in seconds.",
  "cc_dd.p_max_lag": "Maximum allowed time shift when correlating P-wave windows, in seconds.",
  "cc_dd.s_win_before": "Length of the S-wave correlation window before the pick, in seconds.",
  "cc_dd.s_win_after": "Length of the S-wave correlation window after the pick, in seconds.",
  "cc_dd.s_max_lag": "Maximum allowed time shift when correlating S-wave windows, in seconds.",
  "cc_dd.freq_min": "Lower cutoff frequency of the cross-correlation band-pass filter, in Hz.",
  "cc_dd.freq_max": "Upper cutoff frequency of the cross-correlation band-pass filter, in Hz.",
  "cc_dd.filter_pad_seconds": "Extra data loaded on each side of the waveform window before filtering, in seconds.",
  "cc_dd.p_channel": "Channel code or wildcard pattern used for the P-wave component.",
  "cc_dd.s_e_channel": "Channel code or wildcard pattern used for the east S-wave component.",
  "cc_dd.s_n_channel": "Channel code or wildcard pattern used for the north S-wave component.",
  "cc_dd.require_both_s_components": "Require both horizontal components for an S-wave cross-correlation reading.",
  "cc_dd.peak_edge_margin_seconds": "Minimum distance between a correlation peak and the edge of the lag search, in seconds.",
  "cc_dd.s_shift_tolerance_seconds": "Maximum allowed difference between the S-wave shifts measured on the two horizontal components, in seconds.",
  "cc_dd.network": "Network code or wildcard pattern used to locate waveform files for cross-correlation.",
  "cc_dd.worker_count": "Number of CPU workers for cross-correlation. Leave blank for automatic selection.",
  "cc_dd.chunk_size": "Number of event-pair tasks in a CPU work chunk. Leave blank for automatic selection.",
  "threshold_analysis.dpi": "Resolution of the threshold analysis plots, in dots per inch.",
};

function Console({ logs, full = false }: { logs: string[]; full?: boolean }) {
  const [query, setQuery] = useState("");
  const [follow, setFollow] = useState(true);
  const output = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (follow && output.current)
      output.current.scrollTop = output.current.scrollHeight;
  }, [logs, follow]);
  function download() {
    const url = URL.createObjectURL(
      new Blob([logs.join("\n")], { type: "text/plain" }),
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = "seimlai.log";
    link.click();
    URL.revokeObjectURL(url);
  }
  return (
    <section className={`console-panel ${full ? "full-console" : ""}`}>
      <div className="console-heading">
        <span>
          <i className="status-dot" /> LIVE CONSOLE
        </span>
        <button className="plain-button" onClick={download}>
          Download logs ↓
        </button>
      </div>
      <div className="console-tools">
        <input
          aria-label="Search logs"
          placeholder="Search output…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <label>
          <input
            type="checkbox"
            checked={follow}
            onChange={(e) => setFollow(e.target.checked)}
          />{" "}
          Follow
        </label>
      </div>
      <pre ref={output} tabIndex={0} aria-label="Pipeline output">
        {logs.length
          ? logs
            .filter((line) =>
              line.toLowerCase().includes(query.toLowerCase()),
            )
            .join("\n")
          : "Waiting for pipeline output…\n\nStart a workflow to follow execution here."}
      </pre>
      <div className="console-bottom">
        <span>{logs.length} lines retained</span>
        <span>PYTHON / WORKFLOW OUTPUT</span>
      </div>
    </section>
  );
}

function Field({
  name,
  value,
  onChange,
  onValidity,
}: {
  name: string;
  value: Value;
  onChange: (value: Value) => void;
  onValidity: (name: string, valid: boolean) => void;
}) {
  const inputId = useId();
  const helpId = `${inputId}-help`;
  const gpuMode = name === "cc_dd.use_gpu";
  const boolean = typeof value === "boolean" && !gpuMode;
  const complex = Array.isArray(value);
  const nullable = [
    "case_study.personal_folder",
    "model.custom_model_path",
    "cc_dd.worker_count",
    "cc_dd.chunk_size",
  ].includes(name);
  const numeric =
    typeof value === "number" ||
    ["cc_dd.worker_count", "cc_dd.chunk_size"].includes(name);
  const [text, setText] = useState(
    complex ? JSON.stringify(value) : value === null ? "" : String(value),
  );
  const [invalid, setInvalid] = useState(false);
  const [helpHovered, setHelpHovered] = useState(false);
  const [helpFocused, setHelpFocused] = useState(false);
  useEffect(() => {
    setText(
      complex ? JSON.stringify(value) : value === null ? "" : String(value),
    );
  }, [value, complex]);
  useEffect(() => () => onValidity(name, true), [name, onValidity]);
  const label = pretty(name.split(".").at(-1)!);
  const description = name.startsWith("threshold_analysis.thresholds_map.")
    ? "Threshold value plotted for this run. The key encodes the P- and S-wave thresholds in tenths (01-02 means P 0.1 and S 0.2)."
    : configDescriptions[name];
  function edit(raw: string) {
    setText(raw);
    try {
      const parsed = complex
        ? JSON.parse(raw)
        : nullable && raw === ""
          ? null
          : numeric
            ? raw.trim() === ""
              ? NaN
              : Number(raw)
            : raw;
      if (
        (complex && !Array.isArray(parsed)) ||
        (typeof parsed === "number" && !Number.isFinite(parsed))
      )
        throw new Error();
      setInvalid(false);
      onValidity(name, true);
      onChange(parsed);
    } catch {
      setInvalid(true);
      onValidity(name, false);
    }
  }
  return (
    <div
      className={`field ${boolean ? "boolean-field" : complex ? "wide-field" : ""}`}
      style={{ position: "relative" }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <label
          htmlFor={inputId}
          style={{ textTransform: "capitalize", color: "var(--text)", fontWeight: 550 }}
        >
          {label}
          {complex && <small> · list</small>}
        </label>
        {description && (
          <div
            onMouseEnter={() => setHelpHovered(true)}
            onMouseLeave={() => setHelpHovered(false)}
          >
            <span
              role="img"
              tabIndex={0}
              aria-label={`Help for ${label}`}
              aria-describedby={helpId}
              onFocus={(event) =>
                setHelpFocused(event.currentTarget.matches(":focus-visible"))
              }
              onBlur={() => setHelpFocused(false)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setHelpFocused(false);
                  setHelpHovered(false);
                }
              }}
              style={{
                display: "grid",
                placeItems: "center",
                width: 24,
                height: 24,
                border: "1px solid var(--border)",
                borderRadius: "50%",
                color: "var(--muted)",
                cursor: "help",
              }}
            >
              ?
            </span>
            <div
              id={helpId}
              role="tooltip"
              hidden={!helpHovered && !helpFocused}
              style={{
                position: "absolute",
                left: 0,
                zIndex: 2,
                width: "min(320px, 100%)",
                padding: "10px 12px",
                border: "1px solid var(--border)",
                borderRadius: 8,
                background: "var(--surface)",
                boxShadow: "var(--shadow)",
                lineHeight: 1.5,
              }}
            >
              {description}
            </div>
          </div>
        )}
      </div>
      {gpuMode ? (
        <select
          id={inputId}
          aria-describedby={description ? helpId : undefined}
          value={String(value)}
          onChange={(event) => {
            const selected = event.target.value;
            onChange(selected === "auto" ? selected : selected === "true");
          }}
        >
          <option value="auto">Automatic</option>
          <option value="true">Require GPU</option>
          <option value="false">CPU</option>
        </select>
      ) : boolean ? (
        <input
          id={inputId}
          aria-describedby={description ? helpId : undefined}
          type="checkbox"
          checked={value}
          onChange={(e) => onChange(e.target.checked)}
        />
      ) : (
        <input
          id={inputId}
          aria-describedby={description ? helpId : undefined}
          aria-invalid={invalid}
          value={text}
          onChange={(e) => edit(e.target.value)}
          placeholder={value === null ? "Not set" : undefined}
        />
      )}
      {invalid && (
        <small className="field-error">
          {complex
            ? "Enter a valid list, for example [1, 2, 3]."
            : "Enter a valid number."}
        </small>
      )}
    </div>
  );
}

function ConfigFields({
  object,
  path,
  update,
  validity,
}: {
  object: Record<string, Value>;
  path: string[];
  update: (path: string[], value: Value) => void;
  validity: (name: string, valid: boolean) => void;
}) {
  return (
    <div className="form-grid">
      {Object.entries(object).map(([key, value]) =>
        value !== null && typeof value === "object" && !Array.isArray(value) ? (
          <fieldset key={key}>
            <legend>{pretty(key)}</legend>
            <ConfigFields
              object={value}
              path={[...path, key]}
              update={update}
              validity={validity}
            />
          </fieldset>
        ) : (
          <Field
            key={key}
            name={[...path, key].join(".")}
            value={value}
            onChange={(v) => update([...path, key], v)}
            onValidity={validity}
          />
        ),
      )}
    </div>
  );
}

function FileEditor({
  group,
  disabled,
  report,
  onDirty,
}: {
  group: string;
  disabled: boolean;
  report: (error: unknown) => void;
  onDirty: (group: string, dirty: boolean) => void;
}) {
  const [names, setNames] = useState<string[]>([]),
    [name, setName] = useState("");
  const [file, setFile] = useState({ content: "", version: "" });
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const dirty = text !== file.content;
  useEffect(() => {
    onDirty(group, dirty);
    return () => onDirty(group, false);
  }, [group, dirty, onDirty]);
  useEffect(() => {
    let active = true;
    api<string[]>(`/files/${group}`)
      .then((result) => {
        if (active) {
          setNames(result);
          setName(result[0]);
        }
      })
      .catch(report);
    return () => {
      active = false;
    };
  }, [group, report]);
  useEffect(() => {
    if (!name) return;
    let active = true;
    setBusy(true);
    api<typeof file>(`/files/${group}/${encodeURIComponent(name)}`)
      .then((result) => {
        if (active) {
          setFile(result);
          setText(result.content);
          setSaved(false);
        }
      })
      .catch(report)
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [group, name, report]);
  async function save() {
    setBusy(true);
    try {
      const result = await api<typeof file>(
        `/files/${group}/${encodeURIComponent(name)}`,
        "PUT",
        { content: text, version: file.version },
      );
      setFile(result);
      setSaved(true);
    } catch (error) {
      report(error);
    } finally {
      setBusy(false);
    }
  }
  async function upload(upload: File) {
    if (dirty && !confirm("Discard unsaved file edits?")) return;
    setBusy(true);
    try {
      const result = await api<typeof file>(
        `/files/${group}/${encodeURIComponent(name)}`,
        "PUT",
        { content: await upload.text(), version: file.version },
      );
      setFile(result);
      setText(result.content);
      setSaved(true);
    } catch (error) {
      report(error);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [dirty]);
  return (
    <section className="panel file-editor">
      <div className="panel-heading">
        <h3>
          {group === "hypoellipse"
            ? "Stage 04 · HypoEllipse files"
            : "Stage 05 · HypoDD files"}
        </h3>
        <span>
          {saved
            ? "Saved"
            : dirty
              ? "Unsaved edits"
              : "Model & runtime templates"}
        </span>
      </div>
      <div className="toolbar">
        <select
          aria-label={`${group} file`}
          value={name}
          disabled={busy}
          onChange={(e) => {
            if (!dirty || confirm("Discard unsaved file edits?"))
              setName(e.target.value);
          }}
        >
          {names.map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
        <button disabled={disabled || busy || !dirty} onClick={save}>
          Save file
        </button>
        <label className="upload-button">
          Replace selected file
          <input
            type="file"
            disabled={disabled || busy || !name}
            onChange={(e) => {
              if (e.target.files?.[0]) void upload(e.target.files[0]);
              e.target.value = "";
            }}
          />
        </label>
      </div>
      <textarea
        aria-label={`${group} file contents`}
        spellCheck={false}
        value={text}
        disabled={disabled || busy}
        onChange={(e) => {
          setText(e.target.value);
          setSaved(false);
        }}
      />
    </section>
  );
}

export default function Workspace({ onHome }: { onHome: () => void }) {
  const [tab, setTab] = useState<Tab>("runner");
  const [state, setState] = useState<LiveState | null>(null),
    [connected, setConnected] = useState(false);
  const [config, setConfig] = useState<ConfigEnvelope | null>(null),
    [draft, setDraft] = useState<Configuration | null>(null);
  const [creatingCase, setCreatingCase] = useState(false);
  const [cases, setCases] = useState<Case[]>([]),
    [section, setSection] = useState("case_study");
  const [step, setStep] = useState("01"),
    [utility, setUtility] = useState("plot-catalog");
  const [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false);
  const [dark, setDark] = useState(
    () => localStorage.getItem("seimlai-theme") === "dark",
  );
  const invalid = useRef(new Set<string>());
  const [hasInvalid, setHasInvalid] = useState(false);
  const dirtyFiles = useRef(new Set<string>());
  const fileDirty = useRef((group: string, dirty: boolean) => {
    if (dirty) dirtyFiles.current.add(group);
    else dirtyFiles.current.delete(group);
  }).current;
  const [mapVisited, setMapVisited] = useState(false);
  function changeTab(next: Tab) {
    if (next === tab) return;
    if (
      (dirtyFiles.current.size > 0 || hasInvalid) &&
      !confirm(
        "Discard unsaved file edits or invalid field values before changing views?",
      )
    )
      return;
    if (next === "map") setMapVisited(true);
    setTab(next);
  }
  function changeSection(next: string) {
    if (next === section) return;
    if (
      (dirtyFiles.current.size > 0 || hasInvalid) &&
      !confirm(
        "Discard unsaved file edits or invalid field values before changing sections?",
      )
    )
      return;
    setSection(next);
  }
  const report = useRef((problem: unknown) =>
    setError(problem instanceof Error ? problem.message : String(problem)),
  ).current;
  const validity = useRef((name: string, valid: boolean) => {
    if (valid) invalid.current.delete(name);
    else invalid.current.add(name);
    setHasInvalid(invalid.current.size > 0);
  }).current;
  const dirty =
    creatingCase || (!!config && JSON.stringify(config.data) !== JSON.stringify(draft));
  const running = state?.running ?? false;
  const blocked = busy || running || !connected || !config;
  async function loadConfig() {
    const result = await api<ConfigEnvelope>("/config");
    setConfig(result);
    setDraft(structuredClone(result.data));
    setCreatingCase(false);
    invalid.current.clear();
    setHasInvalid(false);
  }
  useEffect(() => {
    void loadConfig().catch(report);
  }, [report]);
  useEffect(() => {
    let socket: WebSocket | null = null,
      timer: ReturnType<typeof setTimeout>,
      disposed = false;
    function connect() {
      socket = new WebSocket(
        `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/live`,
      );
      socket.onopen = () => setConnected(true);
      socket.onmessage = (event) => setState(JSON.parse(event.data));
      socket.onerror = () => socket?.close();
      socket.onclose = () => {
        setConnected(false);
        if (!disposed) timer = setTimeout(connect, 2000);
      };
    }
    connect();
    return () => {
      disposed = true;
      clearTimeout(timer);
      socket?.close();
    };
  }, []);
  useEffect(() => {
    if (tab === "cases") api<Case[]>("/cases").then(setCases).catch(report);
  }, [tab, config, report]);
  useEffect(() => {
    localStorage.setItem("seimlai-theme", dark ? "dark" : "light");
  }, [dark]);
  useEffect(() => {
    if (!dirty && !hasInvalid) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [dirty, hasInvalid]);
  async function action(work: () => Promise<unknown>, message?: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await work();
      if (message) setNotice(message);
    } catch (e) {
      report(e);
    } finally {
      setBusy(false);
    }
  }
  function update(path: string[], value: Value) {
    setDraft((previous) => {
      const next = structuredClone(previous!);
      let target: Record<string, Value> = next;
      for (const key of path.slice(0, -1))
        target = target[key] as Record<string, Value>;
      target[path.at(-1)!] = value;
      return next;
    });
  }
  function run(mode: string) {
    if (dirty || hasInvalid || dirtyFiles.current.size > 0) {
      setError("Save or discard configuration changes before starting a job.");
      return;
    }
    void action(async () => {
      await api("/pipeline/run", "POST", { mode, step, command: utility, version: config!.version });
      setState(await api<LiveState>("/state"));
    });
  }
  function leave() {
    if (
      (!dirty && !hasInvalid && dirtyFiles.current.size === 0) ||
      confirm("Leave the workspace and discard unsaved configuration changes?")
    )
      onHome();
  }
  const changedElsewhere =
    config && state && config.version !== state.config_version;
  return (
    <div className={`workspace ${dark ? "dark" : ""}`}>
      <header className="app-header">
        <div className="app-brand-row">
          <button
            className="brand-button"
            onClick={leave}
            aria-label="Return to home"
          >
            <Brand />
          </button>
          <span className="app-subtitle">
            High-resolution seismic catalog workflow
          </span>
          <div className="header-right">
            <span className={`connection ${connected ? "online" : ""}`}>
              <i />
              {connected ? "Connected" : "Reconnecting…"}
            </span>
            <label className="theme-toggle">
              <input
                type="checkbox"
                checked={dark}
                onChange={(e) => setDark(e.target.checked)}
              />{" "}
              Dark mode
            </label>
          </div>
        </div>
        <nav className="app-tabs" aria-label="Workspace">
          {tabs.map(([id, icon, label]) => (
            <button
              key={id}
              aria-current={tab === id ? "page" : undefined}
              onClick={() => changeTab(id)}
            >
              <span>{icon}</span>
              {label}
              {id === "config" && (dirty || hasInvalid) && (
                <i className="dirty-dot" />
              )}
            </button>
          ))}
        </nav>
      </header>
      <main className={`app-main ${tab === "map" ? "map-main" : ""}`}>
        {error && (
          <div className="message error" role="alert">
            <span>{error}</span>
            <button aria-label="Dismiss error" onClick={() => setError("")}>
              ×
            </button>
          </div>
        )}
        {notice && (
          <div className="message success" role="status">
            {notice}
            <button
              aria-label="Dismiss notification"
              onClick={() => setNotice("")}
            >
              ×
            </button>
          </div>
        )}
        {changedElsewhere && (
          <div className="message warning">
            Settings changed in another session. Reload to use the saved
            configuration.
            <button
              onClick={() => {
                if (
                  (!dirty && !hasInvalid) ||
                  confirm("Discard your local edits and reload saved settings?")
                )
                  void action(loadConfig);
              }}
            >
              Reload settings
            </button>
          </div>
        )}
        {!config && (
          <div className="panel loading-panel">
            <h2>Connecting to the workspace</h2>
            <p>The Python API must be running on port 8000.</p>
            <button onClick={() => void action(loadConfig)}>
              Retry connection
            </button>
          </div>
        )}
        {tab === "runner" && (
          <>
            <section className="panel runner-controls">
              <div className="page-heading">
                <div>
                  <span className="eyebrow">PROCESSING WORKSPACE</span>
                  <h1>Pipeline runner</h1>
                  <p>
                    {running
                      ? `Processing ${state?.current_step ? `stage ${state.current_step}` : "utility"}…`
                      : "Ready to run stages 01–05"}
                  </p>
                </div>
                <div className="toolbar">
                  {running ? (
                    <button
                      className="danger"
                      disabled={busy}
                      onClick={() =>
                        void action(
                          () => api("/pipeline/stop", "POST"),
                          "Stop requested.",
                        )
                      }
                    >
                      ■ Stop
                    </button>
                  ) : (
                    <>
                      <button
                        className="primary"
                        disabled={blocked}
                        onClick={() => run("all")}
                      >
                        ▷ Run full workflow
                      </button>
                      <button
                        disabled={blocked}
                        onClick={() => run("continue")}
                      >
                        Continue (04–05)
                      </button>
                    </>
                  )}
                </div>
              </div>
              <div className="runner-toolbar">
                <div className="toolbar">
                  <label htmlFor="step">Step</label>
                  <select
                    id="step"
                    value={step}
                    onChange={(e) => setStep(e.target.value)}
                  >
                    {(state?.steps ?? []).map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.id} · {s.description}
                      </option>
                    ))}
                  </select>
                  <button disabled={blocked} onClick={() => run("single")}>
                    Run selected
                  </button>
                  <button disabled={blocked} onClick={() => run("from")}>
                    Run from here →
                  </button>
                </div>
                <div className="toolbar">
                  <select
                    aria-label="Utility"
                    value={utility}
                    onChange={(e) => setUtility(e.target.value)}
                  >
                    {Object.entries({
                      "plot-catalog": "Plot catalog",
                      "gamma-analysis": "GaMMA analysis",
                      "plot-hypoellipse": "Plot HypoEllipse",
                      "threshold-analysis": "Threshold analysis",
                    }).map(([value, label]) => (
                      <option value={value} key={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                  <button disabled={blocked} onClick={() => run("utility")}>
                    Execute utility
                  </button>
                </div>
              </div>
            </section>
            <div className="runner-grid">
              <section>
                <div className="section-label">
                  PIPELINE STAGES <span>01 — 05</span>
                </div>
                <div className="info-banner">
                  Stages 04 & 05 require velocity models and runtime templates.
                  <button
                    onClick={() => {
                      setTab("config");
                      setSection("files");
                    }}
                  >
                    Edit files ↗
                  </button>
                </div>
                <div className="stages">
                  {state?.steps.map((s) => (
                    <article className={`stage-card ${s.status}`} key={s.id}>
                      <div className="stage-index">{s.id}</div>
                      <div className="stage-info">
                        <div>
                          <h3>{s.description}</h3>
                          <span className="status-label">{s.status}</span>
                        </div>
                        <progress
                          max="1"
                          value={s.progress}
                          aria-label={`Stage ${s.id} progress`}
                        />
                        <div className="stage-meta">
                          <span>{Math.round(s.progress * 100)}%</span>
                          <span>{s.elapsed.toFixed(1)} s</span>
                        </div>
                        {s.error_message && (
                          <p className="field-error">{s.error_message}</p>
                        )}
                      </div>
                    </article>
                  ))}
                </div>
              </section>
              <Console logs={state?.logs ?? []} />
            </div>
          </>
        )}
        {tab === "cases" && (
          <>
            <div className="page-heading">
              <div>
                <span className="eyebrow">RESEARCH WORKSPACES</span>
                <h1>Case studies</h1>
                <p>
                  Folders in case_studies and the currently configured folder.
                </p>
              </div>
              <div className="toolbar">
                <button
                  className="primary"
                  disabled={blocked || dirty || hasInvalid}
                  onClick={() =>
                    void action(async () => {
                      const defaults = await api<Configuration>("/config/defaults");
                      setDraft(defaults);
                      setCreatingCase(true);
                      setSection("case_study");
                      setTab("config");
                    }, "Choose a new case study name and save to create its configuration folders.")
                  }
                >
                  New case study
                </button>
                <button
                  disabled={busy}
                  onClick={() =>
                    void action(async () => setCases(await api<Case[]>("/cases")))
                  }
                >
                  Refresh ↻
                </button>
              </div>
            </div>
            <div className="case-list">
              {cases.map((item) => (
                <article className="panel case-card" key={item.path}>
                  <span className="case-icon">▱</span>
                  <div>
                    <h3>{item.name}</h3>
                    <p>{item.path}</p>
                    {!item.exists && (
                      <span className="field-error">
                        Folder not found · created when processing starts
                      </span>
                    )}
                  </div>
                  {item.active ? (
                    <span className="pill">Active</span>
                  ) : (
                    <button
                      disabled={blocked || dirty || hasInvalid || !item.exists}
                      onClick={() =>
                        void action(async () => {
                          const result = await api<ConfigEnvelope>(
                            "/cases/select",
                            "POST",
                            { path: item.path, version: config!.version },
                          );
                          setConfig(result);
                          setDraft(structuredClone(result.data));
                        }, `Loaded ${item.name}`)
                      }
                    >
                      Load case study →
                    </button>
                  )}
                </article>
              ))}
            </div>
            {(dirty || hasInvalid) && (
              <p className="muted">
                Save or discard configuration edits before switching studies.
              </p>
            )}
          </>
        )}
        {tab === "config" && config && draft && (
          <>
            <div className="page-heading">
              <div>
                <span className="eyebrow">STUDY PARAMETERS</span>
                <h1>Configuration</h1>
                <p>
                  {creatingCase
                    ? "New case study · default configuration."
                    : dirty || hasInvalid
                    ? "You have unsaved changes."
                    : "All settings match the saved configuration."}
                </p>
              </div>
              <div className="toolbar">
                <button
                  disabled={busy || running}
                  onClick={() => {
                    setDraft(structuredClone(config.data));
                    setCreatingCase(false);
                    invalid.current.clear();
                    setHasInvalid(false);
                    setNotice("Local configuration edits discarded.");
                  }}
                >
                  Discard changes
                </button>
                <button
                  className="primary"
                  disabled={blocked || hasInvalid || !dirty}
                  onClick={() =>
                    void action(async () => {
                      const result = await api<ConfigEnvelope>(
                        "/config",
                        "PUT",
                        { data: draft, version: config.version, new_case: creatingCase },
                      );
                      setConfig(result);
                      setDraft(structuredClone(result.data));
                      setCreatingCase(false);
                    }, "Configuration saved.")
                  }
                >
                  Save configuration
                </button>
              </div>
            </div>
            <div className="configuration-layout">
              <aside className="config-nav" aria-label="Configuration sections">
                {Object.keys(draft).map((key) => (
                  <button
                    className={section === key ? "active" : ""}
                    key={key}
                    onClick={() => changeSection(key)}
                  >
                    {titles[key] ?? pretty(key)}
                  </button>
                ))}
                <button
                  className={section === "files" ? "active" : ""}
                  onClick={() => changeSection("files")}
                >
                  Model & runtime files
                </button>
              </aside>
              <div className="config-content">
                {section === "files" ? (
                  <>
                    {(dirty || hasInvalid) && (
                      <p className="muted">Save the configuration before editing this case study's model and runtime files.</p>
                    )}
                    <FileEditor
                      key={`hypoellipse-${config.version}`}
                      group="hypoellipse"
                      disabled={blocked || dirty || hasInvalid}
                      report={report}
                      onDirty={fileDirty}
                    />
                    <FileEditor
                      key={`hypodd-${config.version}`}
                      group="hypodd"
                      disabled={blocked || dirty || hasInvalid}
                      report={report}
                      onDirty={fileDirty}
                    />
                  </>
                ) : (
                  <section className="panel">
                    <div className="panel-heading">
                      <h2>{titles[section] ?? pretty(section)}</h2>
                      <span>Saved with YAML comments preserved</span>
                    </div>
                    <fieldset disabled={blocked} className="config-fieldset">
                      <ConfigFields
                        key={`${config.version}-${section}`}
                        object={draft[section]}
                        path={[section]}
                        update={update}
                        validity={validity}
                      />
                    </fieldset>
                    {section === "geography" && (
                      <Suspense
                        fallback={
                          <div className="loading-panel">
                            Loading geographic preview…
                          </div>
                        }
                      >
                        <SeismicMap
                          geography={draft.geography}
                          preview
                          onBounds={(bounds) => {
                            for (const [key, value] of Object.entries(bounds))
                              update(["geography", key], value);
                          }}
                        />
                      </Suspense>
                    )}
                  </section>
                )}
              </div>
            </div>
          </>
        )}
        {mapVisited && config && (
          <div hidden={tab !== "map"}>
            <Suspense
              fallback={<div className="loading-screen">Loading 3D map…</div>}
            >
              <SeismicMap
                geography={config.data.geography}
                revision={state?.catalog_revision}
              />
            </Suspense>
          </div>
        )}
        {tab === "logs" && (
          <>
            <div className="page-heading">
              <div>
                <span className="eyebrow">EXECUTION OUTPUT</span>
                <h1>Full logs</h1>
                <p>Search and follow live pipeline output.</p>
              </div>
            </div>
            <Console full logs={state?.logs ?? []} />
          </>
        )}
      </main>
      <footer className="app-footer">
        <span>SeiMLAI · Shared machine workspace</span>
        <span>{running ? "● Pipeline running" : "○ Pipeline idle"}</span>
      </footer>
    </div>
  );
}
