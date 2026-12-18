import type { ExportProgress } from "./renderProgress.ts";
import { apiUrl, loadOperatorBase, saveOperatorBase } from "./operator.ts";
import { mediaPreviewQuery, type MediaPreviewOptions } from "./mediaQuery.ts";
import type { VisibleGap, VisibleSegment } from "./visibleSegments.ts";
import type { VisibleSampleAdjustedSummary, VisibleSampleSummary } from "./visibleSample.ts";
import type { VisibleAdjust } from "./visibleAdjust.ts";
import type { AdjustSource, RecordStamp } from "./visibleAdjustUi.ts";
import type { Preset, PresetsDoc, ThermalValue } from "./presets.ts";
import type { SmartOverlay } from "./smartLabels.ts";
import type { SmartJob } from "./smartSeries.ts";
import type { ErrorHint } from "./connectHint.ts";
import type { OffloadDoc } from "./offloadStatus.ts";
import { runPath, type RunKey } from "./runKey.ts";

/** Site mode: the UI is served from GitHub Pages and talks to a local operator (spec §6.3). */
export const SITE_MODE = import.meta.env.VITE_SITE_MODE === "1";
const storage = (() => { try { return typeof localStorage !== "undefined" ? localStorage : null; } catch { return null; } })();
let BASE = loadOperatorBase(storage, { siteMode: SITE_MODE });
export function operatorBase(): string { return BASE; }
export function setOperatorBase(base: string): void { saveOperatorBase(storage, base); BASE = loadOperatorBase(storage, { siteMode: SITE_MODE }); }
const u = (path: string) => apiUrl(BASE, path);

/** fetch against the operator; cross-origin writes carry X-FRI-Client so the operator's preflight guard passes. */
function req(path: string, init: RequestInit = {}): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers ?? {});
  if (method !== "GET" && method !== "HEAD") headers.set("X-FRI-Client", "1");
  return fetch(u(path), { ...init, headers });
}

export interface Device { backend: string; model: string; serial: string; ip_address: string | null; mac_address: string | null; firmware: string | null; interface: string; }
/** Cumulative GigE transport counters from the driver (null/absent without a real camera). */
export interface Transport { lost?: number | null; dropped?: number | null; incomplete?: number | null; missed_packets?: number | null; resend_requests?: number | null; incomplete_seen_by_app?: number | null; }
export interface Status { state: string; backend?: string | null; device?: Device | null; frames_received?: number; viz_dropped?: number; camera_fps?: number | null; last_error?: string | null; last_error_hint?: ErrorHint | null; transport?: Transport | null; }

async function j<T>(r: Promise<Response>): Promise<T> {
  const res = await r;
  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try {
      const parsed: unknown = JSON.parse(text);
      if (parsed && typeof parsed === "object" && typeof (parsed as { detail?: unknown }).detail === "string") {
        detail = (parsed as { detail: string }).detail;
      }
    } catch {
      // not JSON: fall back to the raw text
    }
    throw new Error(`${res.status} ${detail}`);
  }
  return (await res.json()) as T;
}
export interface VisibleStatus { state: string; restarts?: number; reconnecting?: boolean; segments?: number; gaps?: number; file?: string | null; started_host_ns?: number | null; url?: string; error?: string | null; reason?: string; }
export interface ArmedStatus { trigger: Record<string, unknown>; machine: { state: string; frames_recorded: number; reason: string | null; sustain: number }; watched_value: number | null; watched_roi: number | null; ring_frames: number; pretrigger_frames: number; }
export interface RecordingStatus { state: string; /** The collection the run goes into (idle: the selection; null/"" = Record is refused). */ collection?: string | null; armed?: ArmedStatus; visible?: VisibleStatus; experiment_dir?: string | null; frames_received?: number; frames_written?: number; queue_depth?: number; queue_dropped?: number; frame_id_gaps?: number; transport?: Transport | null; repeated_frames?: number; every_nth?: number; frames_skipped_interval?: number; duration_s?: number; recorded_fps?: number | null; free_space_gb?: number | null; min_free_gb?: number; error?: string | null; experiments_root?: string; last_frame_age_s?: number | null; stream_stalled?: boolean; stream_stalls?: number; stall_threshold_s?: number; }
export interface Previews {
  units: "celsius" | "counts";
  preview: { file: string; frame_index: number; t_s: number; size?: [number, number]; units?: string; sha256: string };
  keyframes: { file: string; count: number; indices: number[]; t_s: number[]; tile?: [number, number]; vmin: number; vmax: number; units?: string; sha256: string };
}
export interface RevealResult { ok: boolean; path: string; error?: string; }
export interface Health { status: string; version: string; app_version?: string; api_version?: string; platform?: string; }
export interface ProfileSuggestion { matches: { id: string; title: string; hits: string[] }[]; fields: (ProfileField & { why: string; source: string })[]; marks: { label: string; key?: string; source: string }[]; }
export interface ProfileField { key: string; label: string; type: "text" | "number"; }
export interface Profile { name: string; fields: ProfileField[]; marks: { label: string; key?: string }[]; }
export const DEFAULT_PROFILE: Profile = { name: "default", fields: [{ key: "operator", label: "Operator", type: "text" }, { key: "sample_id", label: "Sample ID", type: "text" }, { key: "notes", label: "Notes", type: "text" }], marks: [{ label: "event A", key: "a" }, { label: "event B", key: "b" }] };
export interface Hdf5Export { path: string; size_bytes: number; sha256: string; n_frames: number; }
export interface ThermalVideoExport { path: string; frames: number; fps: number; width: number; height: number; vmin: number; vmax: number; units: string; bytes: number; }
/** Progress of an on-demand derived regenerate (background job). */
export interface DerivedJob { state: "running" | "done" | "error" | "idle"; step?: string; done?: number; total?: number; exports?: { name: string; bytes: number }[] | null; error?: string | null;
  /** How the adjusted analysis went (`null` when it was not asked for or has not finished) and whether this job was asked to run it. */
  visible_adjusted?: { status: string; reason?: string | null } | null; visible_adjusted_requested?: boolean; }
/** Options for a media-export render (a window of frames to MP4/GIF with overlays). */
export interface MediaOptions { start: number; stop: number; step?: number; scale?: number; speed?: number; fps?: number | null; fmt: "mp4" | "gif"; with_rois?: boolean; frame_stats?: boolean; timestamp?: boolean; colorbar?: boolean; title?: string | null; plot_roi?: number | null; plot_rois?: number[]; plot_stat?: string; plot_stats?: string[]; plot_series?: string[]; overlay_rois?: number[]; visible_opacity?: number; palette?: string; max_mb?: number; rois?: unknown[] | null; rf_notch?: boolean; }
/** Progress of a media-export render (background job). */
export interface MediaJob { state: "running" | "done" | "error" | "idle"; step?: string; done?: number; total?: number; file?: { name: string; bytes: number; note?: string | null } | null; error?: string | null; }
export interface RangeJob { state: "running" | "done" | "error" | "idle"; done: number; total: number; error?: string | null; }
/** GET/POST /api/collections and PUT /api/collections/selected (backend api/collections_routes.py `_doc`).
 *  `selected`: a collection name, "" = Unsorted (top level), null = nothing selected. */
export interface CollectionInfo { name: string; local: boolean; drive: boolean; offline: boolean; }
export interface CollectionsDoc {
  selected: string | null;
  collections: CollectionInfo[];
  unsorted: { local: number; drive: number };
  unexpected: { library: string; name: string }[];
  drive_connected: boolean;
  /** A drive is registered (connected or not); with !drive_connected the offline index stands in. */
  drive_registered: boolean;
  /** Collection renames, oldest first: browsers re-key per-run state from them (scopeMigration.ts).
   *  Optional: an operator before 0.4.66 does not send it. */
  renames?: { from: string; to: string; at: number }[];
}
/** GET /api/users (backend users.py public_doc): the people at the bench; `current` = who is
 *  using the operator now (remembered across restarts), null = nobody chosen yet. */
export interface UserInfo { id: string; name: string; collections: string[]; last_collection: string | null; profile_name: string | null; avatar?: string | null; }
export interface UsersDoc { current: string | null; users: UserInfo[]; }
/** GET /api/collections/migration (backend api/collections_routes.py `_plan_doc`): a dry run. */
export interface MigrationPlanDoc {
  volume: "local" | "drive";
  base: string;
  target: string;
  moves: { name: string; src: string; dst: string }[];
  conflicts: { name: string; reason: string }[];
  appledouble: number;
  unexpected: string[];
  already_in_target: number;
  busy: string[];
}
/** POST /api/collections/migration result. */
export interface MigrationResultDoc { moved: string[]; failed: { name: string; error: string }[]; skipped: string[]; log: string; }
/** A user-selectable external drive for offload. */
export interface Volume { label: string; mount: string; fstype: string; total_bytes: number; free_bytes: number; is_registered?: boolean; }
/** Storage state: the local root and the registered drive (if any). */
export interface StorageInfo {
  local: { root: string; free_bytes: number; total_bytes: number };
  drive: { mount: string; root: string; connected: boolean; free_bytes?: number; total_bytes?: number } | null;
}
/** Progress of an offload/restore move (background job). */
export interface MoveJob { state: "running" | "done" | "error" | "idle"; to?: "drive" | "local"; done?: number; total?: number; error?: string | null; }
/** How FLIR reacts to RF-on/RF-off events posted by the separate T&C Power RF tool. */
export interface RfLinkEvent { state: string; reason: string | null; forward_w: number | null; ts: string; }
export interface RfLinkStatus { last_event: RfLinkEvent | null; }
export interface ControlSample { ts?: string; setpoint_c?: number; measured_c?: number; applied_w?: number | null; recommended_w?: number; phase?: string; mode?: string; armed?: boolean; forward_w?: number; reverse_w?: number; reflected_fraction?: number; error_c?: number; roi?: string; }
export interface ControlStatus { rf_link_last_event: RfLinkEvent | null; control_last: ControlSample | null; engaged: boolean; }
/** A run's control trace on the relative time axis (frame-aligned). Numeric columns are optional. */
export interface ControlSeries { t_s: number[]; forward_w?: (number | null)[]; reverse_w?: (number | null)[]; reflected_fraction?: (number | null)[]; setpoint_c?: (number | null)[]; measured_c?: (number | null)[]; applied_w?: (number | null)[]; recommended_w?: (number | null)[]; error_c?: (number | null)[]; tune_cap_percent?: (number | null)[]; load_cap_percent?: (number | null)[]; }

export interface Experiment {
  name: string;
  /** The collection the run lives in (null = top level of its root); see lib/runKey.ts keyOf. */
  collection?: string | null;
  path: string;
  size_bytes?: number;
  starred?: boolean;
  tags?: string[];
  /** Display name and free-text notes (labels.json sidecar; the folder name is unchanged). */
  title?: string;
  notes?: string;
  complete: boolean;
  frames_on_disk: number;
  has_metadata?: boolean;
  manifest: Record<string, unknown> | null;
  metadata: Record<string, unknown> | null;
  previews?: Previews | null;
  ir_format?: string | null;
  duration_s?: number;
  n_frames?: number;
  experiment?: Record<string, unknown> | null;
  error?: string;
  started_utc?: string | null;
  /** ROIs stored with the recording (what its derived files were built from). */
  rois?: Record<string, unknown>[] | null;
  /** Which storage the run lives in, and its root (from the union list). */
  library?: "local" | "drive" | "offline";
  root?: string;
  /** Offline = last-seen entry for the registered drive while it is unplugged (not readable). */
  offline?: boolean;
  drive_label?: string;
  last_seen_utc?: string | null;
  /** Post-stop exports still running for this run (null when done); see lib/renderProgress.ts. */
  export?: ExportProgress | null;
}

export interface ExperimentInfo { name: string; path: string; n_frames: number; size_bytes?: number; width: number; height: number; duration_s: number; complete: boolean; ir_format: string | null; conversion: Record<string, unknown> | null; experiment: Record<string, unknown> | null; camera: Record<string, unknown> | null; software: Record<string, unknown> | null; started_utc: string | null; events?: Record<string, unknown>[]; manifest: Record<string, unknown> | null; visible?: { file?: string | null; measured_fps?: number | null; error?: string | null; segments?: VisibleSegment[] | null; gaps?: VisibleGap[] | null } | null; visible_timeline?: VisibleSegment[] | null; visible_alignment?: Record<string, unknown> | null; visible_sample?: VisibleSampleSummary | null; visible_sample_adjusted?: VisibleSampleAdjustedSummary | null; rois?: Record<string, unknown>[] | null; masks?: Record<string, unknown>[] | null; thermal_preview?: { path: string; bytes: number } | null; exports?: { name: string; bytes: number }[];
  /** Predicted range of the served visible video ("full" whenever ffmpeg exists); the route's X-Visible-Range header is authoritative. */
  visible_range?: "full" | "raw-untagged" | null;
  /** Effective visible adjustment: sidecar, else the recorded stamp, else neutral. */
  visible_adjust?: VisibleAdjust & { source: AdjustSource };
  /** The block stamped into metadata.json at record time (unvalidated), or null. */
  visible_adjust_recorded?: Record<string, unknown> | null; }
export interface Timeline { t_s: number[]; frame_id: number[]; }
export interface ExperimentEvent { t_s?: number; type?: string; name?: string; [k: string]: unknown; }
export interface RoiSeries {
  units: "celsius" | "counts";
  t_s: number[];
  frame_id: number[];
  series: Record<string, { value?: (number | null)[]; min?: (number | null)[]; max?: (number | null)[]; mean?: (number | null)[] }>;
  events: ExperimentEvent[];
}

export const api = {
  experiment: (name: RunKey) => j<ExperimentInfo>(req(runPath(name))),
  timeline: (name: RunKey) => j<Timeline>(req(runPath(name, `/timeline`))),
  series: (name: RunKey, rois: unknown[], valid?: { min: number; max: number } | null, maxPoints = 0) =>
    j<RoiSeries>(req(runPath(name, `/series?rois=${encodeURIComponent(JSON.stringify(rois))}${valid ? `&valid=${valid.min},${valid.max}` : ""}${maxPoints ? `&max_points=${maxPoints}` : ""}`))),
  seriesCsvUrl: (name: RunKey, rois: unknown[]) =>
    u(runPath(name, `/export/series.csv?rois=${encodeURIComponent(JSON.stringify(rois))}`)),
  frameExportUrl: (name: RunKey, index: number, format: "csv" | "tiff" | "png" | "npy") =>
    u(runPath(name, `/frames/${index}/export?format=${format}`)),
  exportHdf5: (name: RunKey) =>
    j<Hdf5Export>(req(runPath(name, `/export/hdf5`), { method: "POST" })),
  exportFrames: (name: RunKey, start: number, stop: number, step: number, format: string) =>
    j<{ path: string; frames: number[]; n: number; format: string; size_bytes: number }>(req(runPath(name, `/export/frames`), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ start, stop, step, format }) })),
  exportReport: (name: RunKey) => j<{ path: string; pages: number; size_bytes: number }>(req(runPath(name, `/export/report`), { method: "POST" })),
  reportUrl: (name: RunKey) => u(runPath(name, `/report.pdf`)),
  exportThermalVideo: (name: RunKey) =>
    j<ThermalVideoExport>(req(runPath(name, `/export/thermal-video`), { method: "POST" })),
  /** Persist the ROIs currently on screen into the recording so derived files can match them. */
  putMasks: (name: RunKey, masks: unknown[]) =>
    j<{ masks: number }>(req(runPath(name, `/masks`), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ masks }) })),
  putRois: (name: RunKey, rois: unknown[]) =>
    j<{ rois: number }>(req(runPath(name, `/rois`), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ rois }) })),
  /** Start a background regenerate of the ROI-dependent derived files; poll exportDerivedStatus.
   * `video=false` is the quick option: it skips the slow ROI video encode but still reruns the
   * visible-camera analysis (with its close-up video), plus the ROI plot, CSV and images.
   * `visibleAdjusted` also analyses the adjusted visible video (the run's adjustment), after the raw one. */
  exportDerived: (name: RunKey, video = true, visibleAdjusted = false) => {
    const q = [...(video ? [] : ["video=false"]), ...(visibleAdjusted ? ["visible_adjusted=true"] : [])].join("&");
    return j<DerivedJob>(req(runPath(name, `/export/derived${q ? `?${q}` : ""}`), { method: "POST" }));
  },
  exportDerivedStatus: (name: RunKey) =>
    j<DerivedJob>(req(runPath(name, `/export/derived/status`))),
  /** Start a media-export render (windowed MP4/GIF with overlays); poll mediaStatus. */
  exportMedia: (name: RunKey, opts: MediaOptions) =>
    j<MediaJob>(req(runPath(name, `/export/media`), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(opts) })),
  mediaStatus: (name: RunKey) =>
    j<MediaJob>(req(runPath(name, `/export/media/status`))),
  /** Precompute the display temperature range (the slow whole-run scan) as a job with progress. */
  computeRange: (name: RunKey) =>
    j<RangeJob>(req(runPath(name, `/range/compute`), { method: "POST" })),
  rangeStatus: (name: RunKey) =>
    j<RangeJob>(req(runPath(name, `/range/status`))),
  clipUrl: (name: RunKey, file: string) =>
    u(runPath(name, `/exports/clips/${encodeURIComponent(file)}`)),
  /** A composed preview frame (PNG) for the editor: same overlays as the export, at `index`. */
  mediaPreviewUrl: (name: RunKey, index: number, o: MediaPreviewOptions) =>
    u(runPath(name, `/export/media/preview${mediaPreviewQuery(index, o)}`)),
  exportFileUrl: (name: RunKey, file: string) => u(runPath(name, `/exports/${encodeURIComponent(file)}`)),
  thermalVideoUrl: (name: RunKey) => u(runPath(name, `/thermal_preview.mp4`)),
  frameBuffer: async (name: RunKey, index: number): Promise<ArrayBuffer> => {
    const res = await req(runPath(name, `/frames/${index}`));
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.arrayBuffer();
  },
  /** `signal` aborts the download when the playhead no longer needs the block (lib/frameBlocks.ts). */
  frameBlock: async (name: RunKey, start: number, count: number, rfNotch = false, signal?: AbortSignal): Promise<ArrayBuffer> => {
    const res = await req(runPath(name, `/frames?start=${start}&count=${count}${rfNotch ? "&rf_notch=1" : ""}`), { signal });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.arrayBuffer();
  },
  recordingStart: (name: string, metadata: Record<string, unknown>, visible = false, rois: unknown[] | null = null, nucHold = true, everyNth = 1, masks: unknown[] | null = null, visibleAdjust: RecordStamp | null = null) =>
    j<{ state: string; experiment_dir: string; visible?: VisibleStatus }>(req("/api/recording/start", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name, metadata, visible, rois, masks, nuc_hold: nucHold, every_nth: everyNth, ...(visibleAdjust ? { visible_adjust: visibleAdjust } : {}) }) })),
  recordingStop: () => j<Record<string, unknown>>(req("/api/recording/stop", { method: "POST" })),
  recordingArm: (name: string, metadata: Record<string, unknown>, visible: boolean, rois: unknown[] | null, trigger: unknown, nucHold = true, masks: unknown[] | null = null, visibleAdjust: RecordStamp | null = null) =>
    j<{ state: string }>(req("/api/recording/arm", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name, metadata, visible, rois, masks, trigger, nuc_hold: nucHold, ...(visibleAdjust ? { visible_adjust: visibleAdjust } : {}) }) })),
  recordingDisarm: () => j<Record<string, unknown>>(req("/api/recording/disarm", { method: "POST" })),
  recordingArmStart: () => j<Record<string, unknown>>(req("/api/recording/arm/start", { method: "POST" })),
  recordingStatus: () => j<RecordingStatus>(req("/api/recording/status")),
  recordingEvent: (name: string, note?: string) =>
    j<ExperimentEvent>(req("/api/recording/event", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name, note: note || null }) })),
  patchMetadata: (name: RunKey, experiment: Record<string, unknown>) =>
    j<{ experiment: Record<string, unknown> }>(req(runPath(name, `/metadata`), { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ experiment }) })),
  /** Runs in a collection: omitted = the operator's selected collection, null = the top level. */
  experiments: (collection?: string | null) =>
    j<Experiment[]>(req(collection === undefined ? "/api/experiments" : `/api/experiments?collection=${encodeURIComponent(collection ?? "")}`)),
  collections: () => j<CollectionsDoc>(req("/api/collections")),
  /** Create a collection folder (400 with the reason for an invalid name). */
  addCollection: (name: string) =>
    j<CollectionsDoc>(req("/api/collections", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) })),
  /** Select a collection ("" = Unsorted); 409 while a recording or armed trigger is active. */
  users: () => j<UsersDoc>(req("/api/users")),
  addUser: (name: string) =>
    j<UsersDoc>(req("/api/users", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) })),
  /** Switches user and selects their last collection (409 while recording or armed). */
  setAvatar: (id: string, image: string) =>
    j<UsersDoc>(req(`/api/users/${encodeURIComponent(id)}/avatar`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ image }) })),
  clearAvatar: (id: string) =>
    j<UsersDoc>(req(`/api/users/${encodeURIComponent(id)}/avatar`, { method: "DELETE" })),
  selectUser: (id: string) =>
    j<UsersDoc>(req("/api/users/current", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ id }) })),
  /** Renames a collection on this Mac and the connected SSD (409 while busy or the SSD holding it
   *  is unplugged). */
  renameCollection: (old: string, next: string) =>
    j<CollectionsDoc>(req("/api/collections/rename", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ old, new: next }) })),
  selectCollection: (name: string | null) =>
    j<CollectionsDoc>(req("/api/collections/selected", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) })),
  /** Every run's location (local, connected drive, offline index); collection null = top level. */
  runLocations: () => j<{ collection: string | null; name: string }[]>(req("/api/collections/runs")),
  previewUrl: (name: RunKey) => u(runPath(name, `/preview.png`)),
  visibleVideoUrl: (name: RunKey) => u(runPath(name, `/visible.mp4`)),
  visibleSegmentUrl: (name: RunKey, index: number) => u(runPath(name, `/visible/${index}`)),
  visibleLiveUrl: () => u("/api/visible/live.mjpeg"),
  /** The run's saved visible adjustment (sidecar). `library` omitted = the folder playback reads (local first). */
  setVisibleAdjust: (name: RunKey, a: VisibleAdjust, library?: "local" | "drive") =>
    j<Record<string, unknown>>(req(runPath(name, `/visible-adjust`), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ exposure_ev: a.exposure_ev, brightness: a.brightness, contrast: a.contrast, library }) })),
  clearVisibleAdjust: (name: RunKey, library?: "local" | "drive") =>
    j<{ removed: boolean }>(req(runPath(name, library ? `/visible-adjust?library=${library}` : "/visible-adjust"), { method: "DELETE" })),
  /** The X-Visible-Range header of a visible video URL (reads the headers, then drops the body). */
  visibleRangeHeader: async (url: string): Promise<string | null> => {
    const ctl = new AbortController();
    try {
      const r = await fetch(url, { signal: ctl.signal });
      return r.ok ? r.headers.get("X-Visible-Range") : null;
    } finally { ctl.abort(); }
  },
  getAlignment: () => j<Record<string, unknown>>(req("/api/calibration/visible")),
  putAlignment: (doc: Record<string, unknown>) =>
    j<Record<string, unknown>>(req("/api/calibration/visible", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(doc) })),
  keyframesUrl: (name: RunKey) => u(runPath(name, `/keyframes.png`)),
  regeneratePreviews: (name: RunKey) => j<Previews>(req(runPath(name, `/previews`), { method: "POST" })),
  reveal: (name: RunKey) => j<RevealResult>(req(runPath(name, `/reveal`), { method: "POST" })),
  experimentsSummary: () => j<{ count: number; size_bytes: number; free_space_gb: number }>(req("/api/experiments/summary")),
  profile: () => j<Profile>(req("/api/profile")),
  profileSuggest: (q: string) => j<ProfileSuggestion>(req(`/api/profile/suggest?q=${encodeURIComponent(q)}`)),
  saveProfile: (p: Profile) => j<Profile>(req("/api/profile", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(p) })),
  deleteExperiment: (name: RunKey) =>
    j<{ deleted: string }>(req(runPath(name), { method: "DELETE" })),
  // -- external-drive storage (offload) --
  storage: () => j<StorageInfo>(req("/api/storage")),
  storageVolumes: () => j<Volume[]>(req("/api/storage/volumes")),
  registerDrive: (mount: string) =>
    j<StorageInfo>(req("/api/storage/drive", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ mount }) })),
  forgetDrive: () => j<StorageInfo>(req("/api/storage/drive", { method: "DELETE" })),
  /** Auto-offload: finished runs move to the registered SSD by themselves. */
  offload: () => j<OffloadDoc>(req("/api/storage/offload")),
  setOffload: (settings: { enabled?: boolean; roi_video?: boolean }) =>
    j<OffloadDoc>(req("/api/storage/offload", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(settings) })),
  skipOffloadVideo: (collection: string, name: string) =>
    j<OffloadDoc>(req("/api/storage/offload/skip-video", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ collection, name }) })),
  retryOffload: () => j<OffloadDoc>(req("/api/storage/offload/retry", { method: "POST" })),
  moveExperiment: (name: RunKey, to: "drive" | "local") =>
    j<MoveJob>(req(runPath(name, `/move`), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ to }) })),
  /** Rename a run into another collection of its library ("" = Unsorted); 409 when busy or clashing. */
  moveToCollection: (name: RunKey, to: string, library?: "local" | "drive") =>
    j<Record<string, unknown>>(req(runPath(name, `/collection`), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ to, library }) })),
  migrationPlan: (volume: "local" | "drive", target: string) =>
    j<MigrationPlanDoc>(req(`/api/collections/migration?volume=${volume}&target=${encodeURIComponent(target)}`)),
  applyMigration: (body: { volume: "local" | "drive"; target: string; confirm: string[] }) =>
    j<MigrationResultDoc>(req("/api/collections/migration", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })),
  moveStatus: (name: RunKey) =>
    j<MoveJob>(req(runPath(name, `/move/status`))),
  setLabels: (name: RunKey, body: { starred: boolean; tags: string[]; library?: "local" | "drive"; title?: string; notes?: string }) =>
    j<{ starred: boolean; tags: string[]; title?: string; notes?: string }>(req(runPath(name, `/labels`), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })),
  revealRoot: () => j<RevealResult>(req("/api/experiments/reveal-root", { method: "POST" })),
  health: () => j<Health>(req("/api/health")),
  sdk: () => j<Record<string, unknown>>(req("/api/setup/sdk")),
  discovery: () => j<Record<string, unknown>>(req("/api/setup/discovery")),
  forceIp: (mac: string, ip: string, subnet_mask: string, gateway = "0.0.0.0") =>
    j<{ acked: boolean; camera_ip: string | null; reachable_by_sdk: boolean }>(req("/api/setup/force-ip", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ mac, ip, subnet_mask, gateway }) })),
  devices: (backend: string) => j<Device[]>(req(`/api/camera/devices?backend=${encodeURIComponent(backend)}`)),
  status: () => j<Status>(req("/api/camera/status")),
  info: () => j<Record<string, unknown>>(req("/api/camera/info")),
  setParameters: (values: Record<string, unknown>) =>
    j<{ applied: Record<string, unknown> }>(req("/api/camera/parameters", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ values }) })),
  nuc: () => j<{ ok: boolean }>(req("/api/camera/nuc", { method: "POST" })),
  connect: (backend: string, serial?: string) =>
    j<{ state: string }>(req("/api/camera/connect", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ backend, serial }) })),
  disconnect: () => j<{ state: string }>(req("/api/camera/disconnect", { method: "POST" })),
  // -- RF link (external T&C Power RF-on/off events) --
  rfLinkSettings: () => j<RfLinkStatus>(req("/api/rf-link/settings")),
  putLiveRois: (rois: unknown[]) =>
    j<{ count: number }>(req("/api/live/rois", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ rois }) })),
  /** The operator's per-ROI live feed (smart ROI numbers come only from here; see lib/smartReadout.ts). */
  liveRoiTemps: (signal?: AbortSignal) => j<unknown>(req("/api/live/roi-temps", { signal })),
  /** Stored smart ROI outlines for frame indices [start, start + count) of a recorded run (404 until computed). */
  smartOverlay: (name: RunKey, roiId: number, start: number, count: number, signal?: AbortSignal) =>
    j<SmartOverlay[]>(req(runPath(name, `/smart-roi/${roiId}/overlay?start=${start}&count=${count}`), { signal })),
  /** A recorded run's stored smart ROI series for the plot (404 until computed; parse with lib/smartSeries.ts). */
  smartSeries: (name: RunKey, roiId: number, maxPoints: number) =>
    j<unknown>(req(runPath(name, `/smart-roi/${roiId}?max_points=${maxPoints}`))),
  /** Start (or join) the full-rate smart ROI compute job for a stored smart ROI; poll smartStatus. */
  smartCompute: (name: RunKey, roiId: number) =>
    j<SmartJob>(req(runPath(name, `/smart-roi/${roiId}/compute`), { method: "POST" })),
  smartStatus: (name: RunKey, roiId: number) =>
    j<SmartJob>(req(runPath(name, `/smart-roi/${roiId}/status`))),
  controlStatus: () => j<ControlStatus>(req("/api/control/status")),
  // -- presets (visible adjustment + thermal camera settings + display) --
  presets: () => j<PresetsDoc>(req("/api/presets")),
  /** Create or replace; the operator stamps saved_utc and returns the whole document. */
  putPreset: (p: Preset) =>
    j<PresetsDoc>(req(`/api/presets/${encodeURIComponent(p.name)}`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(p) })),
  deletePreset: (name: string) => j<PresetsDoc>(req(`/api/presets/${encodeURIComponent(name)}`, { method: "DELETE" })),
  renamePreset: (name: string, newName: string) =>
    j<PresetsDoc>(req(`/api/presets/${encodeURIComponent(name)}/rename`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ new_name: newName }) })),
  setLastAppliedPreset: (name: string | null) =>
    j<PresetsDoc>(req("/api/presets/last-applied", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) })),
  /** The connected camera's writable values; 409 without a camera. */
  currentThermal: () => j<{ thermal: Record<string, ThermalValue | null>; left_out: string[] }>(req("/api/presets/current-thermal")),
  controlSeries: (name: RunKey) =>
    j<ControlSeries>(req(runPath(name, `/control`))),
};
