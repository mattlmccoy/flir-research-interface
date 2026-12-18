"""FastAPI application: setup diagnostics, camera control, live frame WebSocket.

Milestone 3 scope: live view only (no recording). Binds to localhost by default; LAN exposure
and authentication are Milestone 10 concerns (brief §5).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import platform
import shutil
import struct
import sys
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictFloat

from flir_research_interface import __version__, offload, storage
from flir_research_interface import labels as labels_mod
from flir_research_interface import visible_adjust_store as vadj_store
from flir_research_interface.acquisition.service import AcquisitionService, ServiceState
from flir_research_interface.acquisition.smart_live import SmartLive
from flir_research_interface.api.collections_routes import (
    RunDep,
    register_collections_routes,
)
from flir_research_interface.api.frames import encode_frame_message
from flir_research_interface.api.offload_routes import register_offload_routes
from flir_research_interface.api.presets_routes import make_presets_router
from flir_research_interface.api.reveal import Runner, contained, reveal
from flir_research_interface.api.smart_roi_routes import (
    compute_stored_smart_rois,
    register_smart_roi_routes,
)
from flir_research_interface.api.users_routes import register_users_routes
from flir_research_interface.busy import BusyInputs, busy_reasons, job_labels
from flir_research_interface.camera import CAMERA_BACKENDS, create_backend
from flir_research_interface.camera.base import CameraBackend, CameraError, DeviceDescriptor, Frame
from flir_research_interface.camera.simulated import HotspotRampScene
from flir_research_interface.collections import (
    RunQuery,
    RunRef,
    collection_name_error,
    load_selection,
    run_name_error,
    scan_root,
)
from flir_research_interface.concurrency import KeyedLocks
from flir_research_interface.dir_size import DirSizeCache
from flir_research_interface.playback.reader import ExperimentReader, list_experiments
from flir_research_interface.recording.recorder import Recorder, RecorderState
from flir_research_interface.sdk_install import detect_and_select, pyspin_fix, pyspin_importable
from flir_research_interface.visible import full_range

logger = logging.getLogger(__name__)


class _VideoSkippedError(Exception):
    """The operator skipped a post-stop video render (it can be rendered later on demand)."""

API_VERSION = "1.1"
"""Handshake version for the site UI (spec §6.3): major mismatch = refuse, minor = banner."""
LOCAL_ORIGIN_RE = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
CLIENT_HEADER = "x-fri-client"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def install_cross_origin_policy(app: FastAPI, *, site_origin: str | None) -> None:
    """CORS for localhost + the site, Private Network Access, and the X-FRI-Client requirement.

    A state-changing request whose ``Origin`` differs from the operator's own host (i.e. the UI
    served from the site, or any other website) must carry ``X-FRI-Client: 1``; the operator-served
    UI (same origin) and local tools without an ``Origin`` header are unaffected.
    """
    from starlette.middleware.cors import CORSMiddleware
    from starlette.requests import Request as StarletteRequest
    from starlette.responses import JSONResponse

    def _cross_origin(request: StarletteRequest) -> bool:
        origin = request.headers.get("origin")
        if not origin:
            return False
        host = request.headers.get("host", "")
        return origin.split("://", 1)[-1].lower() != host.lower()

    @app.middleware("http")
    async def _client_header_guard(request: StarletteRequest, call_next):  # type: ignore[no-untyped-def]
        if (
            request.method not in SAFE_METHODS
            and request.url.path.startswith("/api/")
            and _cross_origin(request)
            and request.headers.get(CLIENT_HEADER) != "1"
        ):
            return JSONResponse(
                {"detail": "browser requests must send the X-FRI-Client: 1 header"},
                status_code=403,
            )
        response = await call_next(request)
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[site_origin] if site_origin else [],
        allow_origin_regex=LOCAL_ORIGIN_RE,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["content-type", CLIENT_HEADER, "if-none-match"],
        expose_headers=["etag", "content-disposition", "x-visible-range"],
        allow_private_network=True,  # Chrome Local Network Access preflight
        max_age=600,
    )


FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


class ConnectRequest(BaseModel):
    backend: str = "simulated"
    serial: str | None = None


class VisibleAdjustIn(BaseModel):
    """Slider values in effect when recording starts; stamped into ``metadata.json``. Strict, so
    ``true`` or ``"1.0"`` are refused rather than coerced before ``validate_adjust`` sees them."""

    exposure_ev: StrictFloat
    brightness: StrictFloat
    contrast: StrictFloat
    preset: str | None = None
    based_on: str | None = None


class VisibleAdjustRequest(BaseModel):
    """A run's saved visible adjustment (PUT body); strict numbers, as ``VisibleAdjustIn``."""

    exposure_ev: StrictFloat
    brightness: StrictFloat
    contrast: StrictFloat
    library: str | None = None  # "local"|"drive"|None (None = first found, local-first)


class RecordingStartRequest(BaseModel):
    name: str
    metadata: dict[str, Any] = {}
    visible: bool = False
    rois: list[dict[str, Any]] | None = None
    masks: list[dict[str, Any]] | None = None  # region masks: colour range + frame stats only
    # NUC right before the recording, then NUCMode=Off until stop so the camera never freezes
    # mid-run (the A70 repeats its image for ~2 s during a NUC); the previous mode is restored.
    nuc_hold: bool = True
    # Periodic (time-lapse) recording: keep every Nth frame (1 = every frame).
    every_nth: int = Field(default=1, ge=1, le=100000)
    visible_adjust: VisibleAdjustIn | None = None


class FrameRangeRequest(BaseModel):
    start: int = 0
    stop: int
    step: int = 1
    format: str = "csv"


class ArmRequest(RecordingStartRequest):
    trigger: dict[str, Any] = {}


class ParametersRequest(BaseModel):
    values: dict[str, Any]


class EventRequest(BaseModel):
    name: str
    note: str | None = None


class MetadataPatch(BaseModel):
    experiment: Any


class RoisRequest(BaseModel):
    rois: list[dict[str, Any]]


class MasksRequest(BaseModel):
    masks: list[dict[str, Any]]


class MediaRequest(BaseModel):
    start: int = 0
    stop: int = 0
    step: int = Field(default=1, ge=1, le=1000)
    scale: int = Field(default=2, ge=1, le=4)
    speed: float = Field(default=1.0, gt=0, le=60)
    fps: float | None = None
    fmt: str = "mp4"
    with_rois: bool = True
    frame_stats: bool = False
    timestamp: bool = True
    colorbar: bool = True
    title: str | None = None
    plot_roi: int | None = None  # legacy single-ROI live plot
    plot_rois: list[int] = Field(default_factory=list)  # legacy: same stats for every ROI
    plot_stat: str = "mean"  # legacy single stat
    plot_stats: list[str] = Field(default_factory=list)  # legacy: stats for every plot_roi
    plot_series: list[str] = Field(default_factory=list)  # per-ROI lines as "<roi_id>:<stat>"
    overlay_rois: list[int] = Field(default_factory=list)  # ROI boxes to draw ([]=all)
    visible_opacity: float = Field(default=0.0, ge=0.0, le=1.0)  # blend visible camera (0 = off)
    palette: str = "inferno"  # color palette for the thermal frame
    max_mb: float = Field(default=0.0, ge=0.0)  # cap output file size (MB); 0 = no limit
    rf_notch: bool = False  # colour the clip with the RF banding removed (numbers stay raw)
    rois: list[dict[str, Any]] | None = None  # when given, persist first (on-screen ROIs)


# frame_id + t_utc first so the control trace (esp. forward_w) aligns to the thermal frames /
# temperature readings for playback plotting; then the controller's own fields.
_CONTROL_CSV_COLUMNS = (
    "frame_id", "t_utc", "ts", "setpoint_c", "measured_c", "applied_w", "recommended_w",
    "phase", "mode", "armed", "forward_w", "reverse_w", "reflected_fraction", "error_c", "roi",
    # appended later (keep existing column order stable): AIT matching-network capacitor readback
    "tune_cap_percent", "load_cap_percent",
)


def _append_control_csv(exp_dir: Path, sample: dict[str, Any]) -> None:
    """Append one control-telemetry row to ``<exp_dir>/exports/control.csv`` (header once)."""
    import csv

    out_dir = exp_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "control.csv"
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(_CONTROL_CSV_COLUMNS)
        w.writerow(["" if sample.get(c) is None else sample.get(c) for c in _CONTROL_CSV_COLUMNS])


def _parse_series(items: list[str]) -> tuple[tuple[int, str], ...]:
    """Parse "<roi_id>:<stat>" strings into (id, stat) pairs, skipping malformed ones."""
    out: list[tuple[int, str]] = []
    for it in items:
        rid, _, stat = it.partition(":")
        if stat and rid.strip().lstrip("-").isdigit():
            out.append((int(rid), stat))
    return tuple(out)


class RfLinkEvent(BaseModel):
    state: str  # "on" | "off"
    forward_w: float | None = None
    reflected_fraction: float | None = None
    reason: str | None = None
    source_ts_ns: int | None = None


class LiveRoisBody(BaseModel):
    rois: list[dict[str, Any]]  # same ROI JSON the recording/media paths accept


class ControlTelemetryBody(BaseModel):
    """One control-loop sample from the RF controller (all fields optional; store what's sent)."""

    ts: str | None = None
    setpoint_c: float | None = None
    measured_c: float | None = None
    applied_w: float | None = None
    recommended_w: float | None = None
    phase: str | None = None
    mode: str | None = None
    armed: bool | None = None
    forward_w: float | None = None
    reverse_w: float | None = None
    reflected_fraction: float | None = None
    error_c: float | None = None
    roi: str | None = None
    tune_cap_percent: float | None = None  # AIT tune capacitor position (GT readback, %)
    load_cap_percent: float | None = None  # AIT load capacitor position (GT readback, %)


class RegisterDriveRequest(BaseModel):
    mount: str


class MoveRequest(BaseModel):
    to: str  # "drive" | "local"
    full_verify: bool = False  # SHA-256 every file (slower) vs size + critical-file checksums


class CollectionMoveRequest(BaseModel):
    to: str  # target collection; "" = Unsorted (the top level)
    library: Literal["local", "drive"] | None = None  # which copy, when the run is on both


class LabelsRequest(BaseModel):
    starred: bool = False
    tags: list[str] = []
    library: str | None = None  # "local"|"drive"|None (None = first found, local-first)
    # Display name + notes (the run folder is never renamed). Omitted = keep; "" or null = clear.
    title: str | None = None
    notes: str | None = None


class ForceIpRequest(BaseModel):
    mac: str
    ip: str
    subnet_mask: str
    gateway: str = "0.0.0.0"


def _make_backend(name: str, *, sim_fps: float) -> CameraBackend:
    if name not in CAMERA_BACKENDS:
        raise HTTPException(400, f"unknown backend {name!r}; known: {sorted(CAMERA_BACKENDS)}")
    if name == "simulated":
        scene = HotspotRampScene(
            background_c=25.0,
            start_c=25.0,
            end_c=200.0,
            ramp_s=60.0,
            center_xy=(320, 240),
            radius_px=40,
        )
        return create_backend("simulated", scene=scene, fps=sim_fps, realtime=True)
    try:
        return create_backend(name)
    except CameraError as exc:
        raise HTTPException(400, str(exc)) from exc


def create_app(
    *,
    default_backend: str = "simulated",
    sim_fps: float = 30.0,
    viz_fps: float = 15.0,
    experiments_root: Path | None = None,
    min_free_gb: float = 2.0,
    reveal_runner: Runner | None = None,
    visible_factory: Callable[[], Any] | None = None,
    site_origin: str | None = None,
    preview_factory: Callable[[], Any] | None = None,
    autoconnect: bool = False,
    autoconnect_backend: str = "spinnaker",
    autoconnect_interval_s: float = 10.0,
    offload_interval_s: float = 30.0,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        app.state.service = None
        app.state.backend_name = None
        app.state.recorder = None
        app.state.visible = None
        app.state.rf_link_owns_run = None
        app.state.rf_link_last_event = None
        app.state.rf_link_pending = None  # RF metadata for the next arm-loop rf-triggered start
        app.state.live_rois = []  # server-side copy of the on-screen ROIs, for the control feed
        app.state.smart_live = SmartLive()  # live smart ROI trackers (attached per camera session)
        # ONE bound method for add and remove: remove_listener compares by identity, and each
        # ``smart_live.on_frame`` access makes a new bound-method object
        app.state.smart_listener = app.state.smart_live.on_frame
        app.state.control_last = None  # last control-telemetry the RF controller posted
        app.state.autoconnect_paused = False  # set by a user disconnect, cleared by a user connect
        # last failed connect (manual or auto) while no camera is connected: raw error + hint
        app.state.connect_failure = None
        # Auto-connect the real camera on startup and keep retrying while none is connected (best
        # effort, in the background so it never delays serving). Only the operator opts in
        # (autoconnect=True); tests never touch the hardware.
        task = None
        if autoconnect and os.environ.get("FRI_NO_AUTOCONNECT") != "1":
            task = asyncio.create_task(_auto_connect_loop())
        offload_task = asyncio.create_task(_offload_loop())
        yield
        offload_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await offload_task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await _finalize_recording()
        svc: AcquisitionService | None = app.state.service
        if svc is not None:
            svc.remove_listener(app.state.smart_listener)
            await run_in_threadpool(svc.disconnect)
            app.state.smart_live.clear()

    app = FastAPI(title="FLIR Research Interface", version=__version__, lifespan=lifespan)
    install_cross_origin_policy(app, site_origin=site_origin)
    app.state.default_backend = default_backend
    app.state.sim_fps = sim_fps
    app.state.viz_fps = viz_fps
    app.state.experiments_root = Path(experiments_root) if experiments_root else Path("experiments")
    app.state.min_free_gb = min_free_gb
    app.state.reveal_runner = reveal_runner

    def service() -> AcquisitionService | None:
        return app.state.service  # type: ignore[no-any-return]

    def recorder() -> Recorder | None:
        return app.state.recorder  # type: ignore[no-any-return]

    app.include_router(make_presets_router(lambda: app.state.experiments_root, service))

    def _smart_ceiling(svc: AcquisitionService) -> None:
        """Give the live smart trackers the top of the camera's active case (°C), for the bounded
        over-range readings; unknown (None) when the backend does not report one."""
        high: float | None = None
        try:
            case = svc.backend.camera_info().get("active_case") or {}
            v = case.get("high_c") if isinstance(case, dict) else None
            high = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
        except Exception:  # noqa: BLE001 - a missing case only drops the ceiling, never the stream
            logger.debug("camera case unavailable for the smart ROI ceiling", exc_info=True)
        app.state.smart_live.set_ceiling(high)

    def _attach_smart(svc: AcquisitionService) -> None:
        """Run the live smart ROI trackers on this session's frames (camera thread)."""
        _smart_ceiling(svc)
        svc.add_listener(app.state.smart_listener)

    def _connect_failed(exc: BaseException, svc: AcquisitionService | None) -> None:
        """Keep the raw error and its plain-language hint for GET /api/camera/status. The service
        diagnosed it on the failed connect; without one (enumerate failed) the raw text stands."""
        st = svc.stats() if svc is not None else {}
        app.state.connect_failure = {
            "last_error": st.get("last_error") or str(exc),
            "last_error_hint": st.get("last_error_hint"),
        }

    def _make_service(cam: CameraBackend) -> AcquisitionService:
        """Every operator-owned camera runs resiliently: it retries the first connect and, if the
        stream drops or stalls, reconnects the same camera with backoff (state -> reconnecting)."""
        return AcquisitionService(cam, auto_reconnect=True, connect_retries=3)

    async def _auto_connect() -> bool:
        """Connect the camera if one is present, so a reboot or a replugged cable comes back
        streaming with no clicks. Best-effort: no camera / no SDK / any error leaves it
        disconnected. Returns whether it connected."""
        cam: CameraBackend | None = None
        svc: AcquisitionService | None = None
        try:
            cam = _make_backend(autoconnect_backend, sim_fps=app.state.sim_fps)
            devs = await run_in_threadpool(cam.enumerate)
            if not devs:
                cam.disconnect()
                app.state.connect_failure = None  # no camera: an older failure no longer applies
                return False
            svc = _make_service(cam)
            await run_in_threadpool(svc.connect, devs[0])
            if app.state.service is not None or app.state.autoconnect_paused:
                await run_in_threadpool(svc.disconnect)  # the user acted while we were connecting
                return False
            _attach_smart(svc)
            svc.start()
            app.state.service = svc
            app.state.backend_name = autoconnect_backend
            app.state.connect_failure = None
            logger.info("auto-connected %s %s", devs[0].model, devs[0].serial)
            return True
        except Exception as exc:  # noqa: BLE001 - best effort; leave disconnected for manual connect
            logger.debug("auto-connect attempt failed: %s", exc)
            if app.state.service is None and not app.state.autoconnect_paused:
                _connect_failed(exc, svc)
            if cam is not None:
                with contextlib.suppress(Exception):
                    cam.disconnect()
            return False

    async def _auto_connect_loop() -> None:
        """Retry every ``autoconnect_interval_s`` while no camera is connected, unless the user
        disconnected on purpose. Once connected, the service's own supervisor handles drops."""
        if autoconnect_backend not in CAMERA_BACKENDS:
            return
        misses = 0
        while True:
            if app.state.service is None and not app.state.autoconnect_paused:
                if await _auto_connect():
                    misses = 0
                else:
                    misses += 1
                    if misses == 1:
                        logger.info("no camera yet; auto-connect will keep retrying every %.0fs",
                                    autoconnect_interval_s)
            await asyncio.sleep(autoconnect_interval_s)

    def _export_roi_series(exp_dir: Path) -> None:
        """Write exports/roi_series.csv for the ROIs stored with the recording (if any)."""
        from flir_research_interface.analysis.export import series_csv

        reader = ExperimentReader(exp_dir)
        rois = reader.metadata.get("rois")
        if not rois or reader.n_frames == 0:
            return
        out_dir = exp_dir / "exports"
        out_dir.mkdir(exist_ok=True)
        (out_dir / "roi_series.csv").write_text(series_csv(reader, rois))
        logger.info("wrote %s", out_dir / "roi_series.csv")

    def _compute_smart_rois(exp_dir: Path) -> None:
        """Full-rate smart ROI series for every smart ROI stored with the recording."""
        compute_stored_smart_rois(app, exp_dir, key=_dir_key(exp_dir))

    def _refresh_smart_rois(exp_dir: Path) -> list[str]:
        """Regenerate: compute only the smart series that is missing or stale (ROI edited).
        Returns the failed computes (one line each)."""
        return compute_stored_smart_rois(
            app, exp_dir, key=_dir_key(exp_dir), only_missing_or_stale=True
        )

    def _write_run_summary(exp_dir: Path) -> None:
        """README.txt + exports/roi_plot.png + peak_frame(.png|_rois.png), derived, regenerable."""
        from flir_research_interface.analysis.annotate import write_annotated_frames
        from flir_research_interface.analysis.run_summary import write_run_summary

        reader = ExperimentReader(exp_dir)
        logger.info("run summary: %s", write_run_summary(reader))
        if reader.n_frames:
            logger.info("peak frames: %s", write_annotated_frames(reader))

    def _analyse_visible_sample(exp_dir: Path, adjusted: bool = False) -> dict[str, Any]:
        """exports/visible_sample.* from the visible video around the sample (derived); with
        ``adjusted``, exports/visible_sample_adjusted.* on the run's effective visible adjustment
        (``visible_adjust_store.effective_adjust``). Returns the summary.

        ``analyse_visible_sample`` reports its problems in the summary instead of raising, so a
        ``failed`` status, or a plot that could not be drawn, is logged here by run name."""
        from flir_research_interface.analysis.visible_sample_run import analyse_visible_sample

        reader = ExperimentReader(exp_dir)
        what = "visible sample"
        if adjusted:
            values, source = vadj_store.effective_adjust(exp_dir, reader.metadata)
            summary = analyse_visible_sample(reader, adjust={**values, "source": source})
            what = "adjusted visible sample"
        else:
            summary = analyse_visible_sample(reader)
        if summary.get("status") == "failed":
            logger.warning("%s analysis failed for %s: %s", what, exp_dir.name,
                           summary.get("reason"))
        if summary.get("plot_error"):
            logger.warning("%s plot not drawn for %s: %s", what, exp_dir.name,
                           summary["plot_error"])
        return summary

    app.state.render_tasks = set()
    app.state.finalizing = set()  # recorders a _finalize_recording is stopping right now
    # run dirs from before rec.stop until the post-stop exports (which hold the render lock) are
    # scheduled; covers the visible-recorder stop, which writes into the run dir by path
    app.state.stopping_dirs = set()
    app.state.exporting = set()  # run dirs whose post-stop exports have not finished
    app.state.export_progress = {}  # run dir -> {"step", "done", "total"} of its post-stop exports
    app.state.skip_video = set()  # run dirs whose post-stop video render the operator skipped
    # job records and render locks are keyed by RunRef.key ("<collection>/<name>" or "<name>")
    app.state.derived_jobs = {}  # run key -> progress record for on-demand regenerate
    app.state.move_jobs = {}  # run key -> progress record for an offload/restore move
    app.state.media_jobs = {}  # run key -> progress record for a media-export render
    app.state.range_jobs = {}  # run key -> progress record for the display-range scan
    # one lock per experiment so the post-stop auto-render and an on-demand regenerate never write
    # that run's thermal-video files at the same time
    app.state.render_locks = KeyedLocks()

    def _render_thermal_video(exp_dir: Path) -> None:
        """exports/thermal_preview.mp4 (clean), and thermal_preview_rois.mp4 (ROIs drawn) when the
        operator turned the ROI video on (it is the slowest export and holds the run off the SSD).
        Either render stops when the operator skips it; both can be rendered later on demand."""
        from flir_research_interface.analysis import thermal_video

        here = exp_dir.resolve()
        prog = app.state.export_progress.setdefault(here, {})

        def _render(step: str, **kw: Any) -> None:
            if here in app.state.skip_video:
                raise _VideoSkippedError

            def _cb(done: int, total: int) -> None:
                if here in app.state.skip_video:
                    raise _VideoSkippedError
                prog.update(step=step, done=done, total=total)

            prog.update(step=step, done=0, total=0, started=time.monotonic())
            thermal_video.render_thermal_video(reader, on_progress=_cb, **kw)

        reader = ExperimentReader(exp_dir)
        _render("thermal video")
        if reader.metadata.get("rois") and offload.load_offload(
            Path(app.state.experiments_root)
        )["roi_video"]:
            _render("ROI video", with_rois=True)

    def _schedule_post_stop_exports(exp_dir: Path) -> None:
        """ROI series, run summary, visible sample analysis, then the thermal video, without
        holding the stop: on a long run these take minutes (19k frames: ~7 min), and a
        Stop/Disconnect that hangs that long invites repeat clicks. All are derived and
        regenerable from the run's store."""

        here = exp_dir.resolve()
        app.state.exporting.add(here)

        async def _job() -> None:
            try:
                await _exports()
            finally:
                app.state.exporting.discard(here)
                app.state.export_progress.pop(here, None)
                app.state.skip_video.discard(here)
            await app.state.offload_sweep()  # the run may now go to the SSD

        async def _exports() -> None:
            async with app.state.render_locks.get(_dir_key(exp_dir)):
                steps: tuple[tuple[str, Callable[[Path], Any]], ...] = (
                    # smart series first: the ROI CSV and run summary read them (Task 6)
                    ("smart ROI series", _compute_smart_rois),
                    ("automatic ROI series export", _export_roi_series),
                    ("run summary", _write_run_summary),
                    ("visible sample analysis", _analyse_visible_sample),
                    ("thermal preview video render", _render_thermal_video),
                )
                for i, (step, fn) in enumerate(steps, 1):
                    app.state.export_progress[here] = {
                        "step": step, "done": 0, "total": 0, "index": i, "steps": len(steps),
                        "started": time.monotonic(),
                    }
                    try:
                        await run_in_threadpool(fn, exp_dir)
                    except _VideoSkippedError:
                        logger.info("%s skipped by the operator for %s", step, exp_dir)
                    except Exception:  # noqa: BLE001 - a convenience file must never surface
                        logger.exception("%s failed for %s", step, exp_dir)

        task = asyncio.create_task(_job())
        app.state.render_tasks.add(task)
        task.add_done_callback(app.state.render_tasks.discard)

    def _visible_status() -> dict[str, Any]:
        vis = app.state.visible
        if vis is not None:
            return vis.stats()  # type: ignore[no-any-return]
        if visible_factory is None:
            return {"state": "unavailable", "reason": "ffmpeg or RTSP credentials not configured"}
        return {"state": "idle"}

    async def _finalize_recording() -> dict[str, Any] | None:
        # Any stop path (operator stop, disarm, disconnect, shutdown, or the RF-link) relinquishes
        # RF-link ownership, so a later run can never be mistaken for the link-owned one.
        app.state.rf_link_owns_run = None
        # Thermal data first (the science record), then the visible video; the visible stop may
        # wait on ffmpeg and must never delay or endanger the manifest.
        # Claim this run's recorder and visible recorder BEFORE any await: a finalize may take
        # minutes, and the operator can reconnect and start a new run meanwhile. A finalize must
        # only ever touch the run it began with (2026-09-30: a stale finalize stopped the next
        # run's visible recorder). A recorder another finalize already owns is left to it.
        rec = recorder()
        if rec is not None and rec in app.state.finalizing:
            rec = None
        if rec is not None:
            app.state.finalizing.add(rec)
        vis = app.state.visible
        app.state.visible = None
        manifest = None
        stopping: Path | None = None
        try:
            if rec is not None and rec.experiment_dir is not None:
                stopping = rec.experiment_dir.resolve()
                app.state.stopping_dirs.add(stopping)
            manifest, exp_dir = await _finalize_claimed(rec, vis)
            if manifest is not None and exp_dir is not None:
                _schedule_post_stop_exports(exp_dir)
                try:
                    app.state.offload_queue(exp_dir)
                except Exception:  # noqa: BLE001 - the run is safe on the Mac either way
                    logger.exception("could not queue %s for auto-offload", exp_dir)
        finally:
            if stopping is not None:
                app.state.stopping_dirs.discard(stopping)
        return manifest

    async def _finalize_claimed(
        rec: Recorder | None, vis: Any
    ) -> tuple[dict[str, Any] | None, Path | None]:
        """Stop the claimed thermal recorder, then the visible one; (manifest, run dir)."""
        manifest = None
        exp_dir = None
        if rec is not None:
            exp_dir = rec.experiment_dir
            if rec.state in (RecorderState.RECORDING, RecorderState.ERROR):
                svc_now = service()
                if svc_now is not None and rec.state == RecorderState.RECORDING:
                    try:  # camera housekeeping at stop: FPA/housing temperature explains drift
                        info_now = await run_in_threadpool(svc_now.backend.camera_info)
                        rec.note_event(
                            "camera_state",
                            {
                                "when": "stop",
                                "device_temperature_c": info_now.get("device_temperature_c"),
                                "nuc_count": info_now.get("nuc_count"),
                            },
                        )
                    except Exception:  # noqa: BLE001 - never delay or endanger the stop
                        logger.debug("camera_state at stop unavailable", exc_info=True)
                try:
                    manifest = await run_in_threadpool(rec.stop)
                finally:
                    app.state.finalizing.discard(rec)
            else:
                app.state.finalizing.discard(rec)
            if app.state.recorder is rec:  # a new run may already own the slot
                app.state.recorder = None
                _nuc_hold_end()
        if vis is not None:
            try:
                visible_info = await run_in_threadpool(vis.stop)
            except Exception as exc:  # noqa: BLE001 - report, never raise past the thermal finalize
                logger.exception("visible recorder stop failed")
                visible_info = {"state": "error", "error": str(exc)}
            if manifest is not None:
                manifest["visible"] = visible_info
        return manifest, exp_dir

    # -- health / setup --------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "app_version": __version__,
            "api_version": API_VERSION,
            "platform": platform.platform(),
        }

    @app.get("/api/setup/sdk")
    def setup_sdk() -> dict[str, Any]:
        sel = detect_and_select()
        ok, detail = pyspin_importable()
        return {
            "system": sel.system,
            "machine": sel.machine,
            "python_tag": sel.python_tag,
            "supported": sel.supported,
            "reason": sel.reason,
            "sdk_artifact_hint": sel.sdk_artifact_hint,
            "pyspin_glob": sel.pyspin_glob,
            "pyspin_search_dirs": list(sel.pyspin_search_dirs),
            "sdk_local": sel.sdk_local,
            "pyspin_local": sel.pyspin_local,
            "steps": list(sel.steps),
            "pyspin_importable": ok,
            "pyspin_detail": detail,
            "pyspin_fix": None if ok else pyspin_fix(sel.pyspin_local, sys.executable),
        }

    @app.get("/api/setup/discovery")
    def setup_discovery() -> dict[str, Any]:
        from flir_research_interface.camera import gvcp

        out: dict[str, Any] = {"host_interfaces": [], "gvcp_devices": [], "spinnaker_devices": []}
        try:
            out["host_interfaces"] = [i.__dict__ for i in gvcp.host_interfaces()]
            for hit in gvcp.discover():
                d = hit.device
                entry = {
                    "via_interface": hit.interface.name,
                    "host_ip": f"{hit.interface.ip}/{hit.interface.netmask}",
                    "model": d.model,
                    "manufacturer": d.manufacturer,
                    "firmware": d.device_version,
                    "serial": d.serial,
                    "mac": d.mac,
                    "camera_ip": f"{d.current_ip}/{d.subnet_mask}",
                    "reachable_by_sdk": hit.reachable_by_sdk,
                    **gvcp.diagnose(hit),
                    "fix": list(
                        gvcp.host_fix_commands(
                            d,
                            system=platform.system(),
                            interface=hit.interface.name,
                            service_name=hit.interface.service_name,
                        )
                    )
                    if not hit.reachable_by_sdk
                    else [],
                }
                out["gvcp_devices"].append(entry)
        except Exception as exc:  # noqa: BLE001
            out["gvcp_error"] = f"{type(exc).__name__}: {exc}"
        if "spinnaker" in CAMERA_BACKENDS:
            try:
                cam = create_backend("spinnaker")
                out["spinnaker_devices"] = [d.__dict__ for d in cam.enumerate()]
                cam.disconnect()
            except Exception as exc:  # noqa: BLE001
                out["spinnaker_error"] = f"{type(exc).__name__}: {exc}"
        from flir_research_interface.net_diagnostics import (
            configured_camera_warning,
            subnet_warnings,
        )
        from flir_research_interface.visible.rtsp import credentials

        out["warnings"] = subnet_warnings(out["host_interfaces"], out["gvcp_devices"])
        dotenv = Path(__file__).resolve().parents[2] / ".env"  # backend/.env
        camera_host = credentials(dotenv if dotenv.exists() else None)[0]
        unreachable = configured_camera_warning(
            out["host_interfaces"], camera_host, out["gvcp_devices"]
        )
        if unreachable is not None:
            out["warnings"].append(unreachable)
        return out

    # -- camera ----------------------------------------------------------------------------

    @app.post("/api/setup/force-ip")
    def setup_force_ip(req: ForceIpRequest) -> dict[str, Any]:
        """GigE Vision FORCEIP: give the camera (by MAC) a temporary address until it reboots."""
        from flir_research_interface.camera import gvcp

        hit = next((h for h in gvcp.discover() if h.device.mac.lower() == req.mac.lower()), None)
        if hit is None:
            raise HTTPException(404, f"no camera with MAC {req.mac} answered discovery")
        try:
            acked = gvcp.force_ip(hit, req.ip, req.subnet_mask, req.gateway)
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        after = next((h for h in gvcp.discover() if h.device.mac.lower() == req.mac.lower()), None)
        return {
            "acked": acked,
            "camera_ip": f"{after.device.current_ip}/{after.device.subnet_mask}" if after else None,
            "reachable_by_sdk": after.reachable_by_sdk if after else False,
        }

    @app.get("/api/camera/devices")
    def devices(backend: str | None = None) -> list[dict[str, Any]]:
        name = backend or app.state.default_backend
        cam = _make_backend(name, sim_fps=app.state.sim_fps)
        try:
            return [d.__dict__ for d in cam.enumerate()]
        except CameraError as exc:
            raise HTTPException(500, str(exc)) from exc
        finally:
            cam.disconnect()

    @app.post("/api/camera/connect")
    async def connect(req: ConnectRequest) -> dict[str, Any]:
        if service() is not None:
            raise HTTPException(409, "already connected; disconnect first")
        cam = _make_backend(req.backend, sim_fps=app.state.sim_fps)
        svc: AcquisitionService | None = None
        try:
            devs = await run_in_threadpool(cam.enumerate)
            if not devs:
                raise HTTPException(404, "no camera found")
            chosen: DeviceDescriptor | None = next(
                (d for d in devs if req.serial is None or d.serial == req.serial), None
            )
            if chosen is None:
                raise HTTPException(404, f"no camera with serial {req.serial!r}")
            svc = _make_service(cam)
            await run_in_threadpool(svc.connect, chosen)
            _attach_smart(svc)
            svc.start()
        except CameraError as exc:
            cam.disconnect()
            _connect_failed(exc, svc)
            raise HTTPException(500, str(exc)) from exc
        except HTTPException:
            cam.disconnect()
            raise
        app.state.service = svc
        app.state.backend_name = req.backend
        app.state.autoconnect_paused = False
        app.state.connect_failure = None
        return {"state": svc.state.value, "device": chosen.__dict__}

    @app.post("/api/camera/disconnect")
    async def disconnect() -> dict[str, Any]:
        # Capture the session this click is about BEFORE the (possibly slow) finalize: if the
        # operator reconnects meanwhile, the new session is not ours to disconnect.
        svc = service()
        app.state.autoconnect_paused = True  # a deliberate disconnect must stick
        app.state.connect_failure = None
        await _finalize_recording()  # never lose a recording because the operator disconnected
        if svc is None or service() is not svc:
            return {"state": ServiceState.DISCONNECTED.value}
        svc.remove_listener(app.state.smart_listener)
        await run_in_threadpool(svc.disconnect)
        # only now is the camera thread stopped: clearing earlier could let one more frame rebuild
        # trackers and carry this session's hold timer / baseline into the next one
        app.state.smart_live.clear()
        if service() is svc:
            app.state.service = None
            app.state.backend_name = None
        return {"state": ServiceState.DISCONNECTED.value}

    @app.get("/api/camera/status")
    def status() -> dict[str, Any]:
        svc = service()
        if svc is None:
            failure = getattr(app.state, "connect_failure", None) or {}
            return {"state": ServiceState.DISCONNECTED.value, "backend": None, "device": None,
                    "last_error": failure.get("last_error"),
                    "last_error_hint": failure.get("last_error_hint")}
        st = svc.stats()
        try:
            st["transport"] = svc.backend.transport_stats()
        except Exception:  # noqa: BLE001 - diagnostics only
            st["transport"] = None
        st["backend"] = app.state.backend_name
        st["device"] = svc.device.__dict__ if svc.device else None
        return st

    @app.get("/api/camera/info")
    async def info() -> dict[str, Any]:
        svc = service()
        if svc is None:
            raise HTTPException(409, "not connected")
        return await run_in_threadpool(svc.backend.camera_info)

    @app.post("/api/camera/parameters")
    async def camera_parameters(req: ParametersRequest) -> dict[str, Any]:
        """Write object parameters / case / NUC mode / frame rate. Locked while recording (§30)."""
        svc = service()
        if svc is None:
            raise HTTPException(409, "not connected")
        rec = recorder()
        if rec is not None and rec.state == RecorderState.RECORDING:
            raise HTTPException(409, "camera parameters are locked while recording")
        try:
            applied = await run_in_threadpool(svc.backend.set_parameters, req.values)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except CameraError as exc:
            raise HTTPException(500, str(exc)) from exc
        if "CurrentCase" in req.values:  # the measurement range moved: so does the ceiling
            await run_in_threadpool(_smart_ceiling, svc)
        return {"applied": applied}

    @app.post("/api/camera/nuc")
    async def camera_nuc() -> dict[str, Any]:
        """Trigger a NUC now. Allowed during recording; the request is logged as an event."""
        svc = service()
        if svc is None:
            raise HTTPException(409, "not connected")
        try:
            await run_in_threadpool(svc.backend.execute, "NUCAction")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except CameraError as exc:
            raise HTTPException(500, str(exc)) from exc
        rec = recorder()
        if rec is not None and rec.state == RecorderState.RECORDING:
            rec.note_event("nuc", {"source": "operator"})
        return {"ok": True}

    @app.get("/api/calibration/visible")
    def get_visible_alignment() -> dict[str, Any]:
        from flir_research_interface.analysis.calibration import load_alignment

        doc = load_alignment(app.state.experiments_root)
        if doc is None:
            raise HTTPException(404, "no visible alignment stored yet")
        return doc

    @app.put("/api/calibration/visible")
    async def put_visible_alignment(request: Request) -> dict[str, Any]:
        """Store the browser-fitted visible→IR homography for every client and future recordings."""
        from flir_research_interface.analysis.calibration import save_alignment

        try:
            body = await request.json()
            return await run_in_threadpool(save_alignment, app.state.experiments_root, body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def _active_profile() -> dict[str, Any]:
        """The current user's project profile, else the shared lab profile."""
        from flir_research_interface.analysis.profile import load_profile
        from flir_research_interface.users import current_user, user_profile

        root = app.state.experiments_root
        user = current_user(root)
        return user_profile(user, root) if user is not None else load_profile(root)

    @app.get("/api/profile/suggest")
    def profile_suggest(q: str = "") -> dict[str, Any]:
        """Offline profile builder: fields + marks suggested for a free-text description."""
        from flir_research_interface.analysis.profile_library import suggest

        return suggest(q[:500])

    @app.get("/api/profile")
    def get_profile() -> dict[str, Any]:
        return _active_profile()

    @app.put("/api/profile")
    async def put_profile(request: Request) -> dict[str, Any]:
        """Store the project profile (metadata fields + mark buttons) for every client."""
        from flir_research_interface.analysis.profile import save_profile
        from flir_research_interface.users import (
            UserError,
            current_user,
            save_user_profile,
            sync_users,
        )

        root = app.state.experiments_root
        try:
            body = await request.json()
            user = current_user(root)
            # each person keeps their own profile; the shared file is the template
            if user is not None:
                saved = await run_in_threadpool(save_user_profile, root, user["id"], body)
                await run_in_threadpool(sync_users, root, dict(_roots()).get("drive"))
                return saved
            return await run_in_threadpool(save_profile, root, body)
        except UserError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/visible/live.mjpeg")
    def visible_live() -> Response:
        """Low-rate MJPEG of the visible camera; one ffmpeg per viewer, killed on disconnect."""
        from starlette.background import BackgroundTask
        from starlette.responses import StreamingResponse

        from flir_research_interface.visible.preview import MAX_VIEWERS

        if preview_factory is None:
            raise HTTPException(
                503, "visible preview unavailable: ffmpeg or RTSP credentials not configured"
            )
        viewers: set[Any] = app.state.__dict__.setdefault("preview_viewers", set())
        for stale in [v for v in viewers if getattr(v, "_closed", False)]:
            viewers.discard(stale)
        if len(viewers) >= MAX_VIEWERS:
            raise HTTPException(409, f"visible preview already open in {MAX_VIEWERS} viewers")
        relay = preview_factory()
        viewers.add(relay)

        def _done() -> None:
            relay.close()
            viewers.discard(relay)

        return StreamingResponse(
            relay.aiter(),
            media_type=relay.content_type,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(_done),
        )

    # -- RF link (external RF on/off events from the T&C tool) -----------------------------

    @app.get("/api/rf-link/settings")
    def get_rf_link_settings() -> dict[str, Any]:
        """RF-link status. Start/stop policy now lives in the recording trigger ("on RF signal"),
        so this only reports the last received RF event for display."""
        return {"last_event": app.state.rf_link_last_event}

    @app.post("/api/rf-link/event")
    async def rf_link_event(ev: RfLinkEvent) -> dict[str, Any]:
        """RF on/off edge from the T&C/CXN tool. Recording start/stop is unified into the armed-
        trigger system: an RF-on edge starts a recording ONLY when an "on RF signal" trigger is
        armed (the arm loop then creates the recorder, with pre-trigger); an RF-off edge stops a
        recording armed to end on RF. Either edge also marks the timeline while a recording runs.
        Always returns 200 with the resulting state."""
        armer = app.state.armer
        triggered = ""
        if ev.state == "on" and armer is not None and armer.signal_rf(True):
            app.state.rf_link_pending = {  # picked up by the arm loop's start event
                "forward_w": ev.forward_w, "reflected_fraction": ev.reflected_fraction,
            }
            triggered = "start"
        elif ev.state == "off" and armer is not None and armer.signal_rf(False):
            triggered = "stop"
        rec = recorder()
        if rec is not None and rec.state == RecorderState.RECORDING:
            label = "RF ON" if ev.state == "on" else "RF OFF"
            note = (
                f"{ev.forward_w:.1f} W"
                if ev.state == "on" and ev.forward_w is not None
                else (ev.reason or "")
            )
            rec.note_event("annotation", {"name": label, "note": note})
        rec_now = recorder()
        recording = rec_now is not None and rec_now.state == RecorderState.RECORDING
        run_name = (
            rec_now.experiment_dir.name
            if recording and rec_now is not None and rec_now.experiment_dir
            else None
        )
        app.state.rf_link_last_event = {
            "state": ev.state,
            "reason": ev.reason,
            "forward_w": ev.forward_w,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        return {"recording": recording, "run": run_name, "triggered": triggered}

    # -- live temperature feed + control telemetry (closed-loop thermal control) ------------

    @app.put("/api/live/rois")
    def put_live_rois(body: LiveRoisBody) -> dict[str, Any]:
        """Sync the on-screen ROIs to the operator so the control feed can measure them.

        The UI holds ROIs client-side; a separate controller (TC-POWER/CXN) has no access to
        them, so the browser pushes them here for GET /api/live/roi-temps to use.
        """
        app.state.live_rois = _rois_with_labels(body.rois) if body.rois else []
        app.state.smart_live.set_rois(app.state.live_rois)
        return {"count": len(app.state.live_rois)}

    @app.get("/api/live/roi-temps")
    def live_roi_temps() -> dict[str, Any]:
        """Per-ROI °C from the latest acquired frame, with an explicit freshness/validity contract
        (see analysis/live_temps). Polled by the RF controller each control tick."""
        from flir_research_interface.analysis.live_temps import live_roi_payload

        svc = service()
        acquiring = svc is not None and svc.state == ServiceState.ACQUIRING
        frame = svc.latest() if svc is not None else None
        return live_roi_payload(
            counts=frame.counts if frame is not None else None,
            ir_format=frame.ir_format if frame is not None else None,
            rois=list(app.state.live_rois),
            acquiring=acquiring,
            frame_id=frame.frame_id if frame is not None else None,
            host_ts_ns=frame.host_timestamp_ns if frame is not None else None,
            now_ns=time.time_ns(),
            smart=app.state.smart_live.latest(),
        )

    @app.post("/api/control/telemetry")
    def control_telemetry(body: ControlTelemetryBody) -> dict[str, Any]:
        """Record one control-loop sample: mark the run timeline + append exports/control.csv.

        A no-op ack when not recording (control may run before the operator hits record)."""
        sample = {k: v for k, v in body.model_dump().items() if v is not None}
        sample.setdefault("ts", datetime.now(timezone.utc).isoformat())
        app.state.control_last = sample
        rec = recorder()
        recording = rec is not None and rec.state == RecorderState.RECORDING
        if recording and rec is not None:
            stored = rec.note_event("control", sample)  # stamps frame_id + t_utc
            exp_dir = rec.experiment_dir  # always set while RECORDING
            if exp_dir is not None:
                _append_control_csv(exp_dir, stored)
        return {"recording": recording, "stored": sample}

    @app.get("/api/control/status")
    def control_status() -> dict[str, Any]:
        """Live RF/control state for the recording-page indicator + UI gating: last RF edge, last
        telemetry, and whether the RF generator is currently linked (recent posts)."""
        from flir_research_interface.rf_status import rf_engaged

        return {
            "rf_link_last_event": app.state.rf_link_last_event,
            "control_last": app.state.control_last,
            "engaged": rf_engaged(
                app.state.control_last, app.state.rf_link_last_event, datetime.now(timezone.utc)
            ),
        }

    def _job_tables() -> dict[str, dict[Any, dict[str, Any]]]:
        """Every per-run job table, keyed by RunRef.key (smart: (run key, roi id) tuples)."""
        return {
            "move": app.state.move_jobs,
            "derived": app.state.derived_jobs,
            "media": app.state.media_jobs,
            "range": app.state.range_jobs,
            "smart": app.state.smart_jobs,
        }

    def _busy() -> list[str]:
        """Why the operator must not be interrupted right now (empty when idle)."""
        from flir_research_interface.rf_status import rf_engaged

        rec = recorder()
        # A running job is also a render_task, so it is reported twice (its label and the
        # background-task count). That double-reporting is intentional: the labels say what, the
        # count catches work that has no job record (the post-stop exports).
        running = job_labels(_job_tables())
        return busy_reasons(
            BusyInputs(
                recording=rec is not None and rec.state == RecorderState.RECORDING,
                finalizing=bool(app.state.finalizing) or bool(app.state.stopping_dirs),
                armed=app.state.armer is not None,
                control_engaged=rf_engaged(
                    app.state.control_last,
                    app.state.rf_link_last_event,
                    datetime.now(timezone.utc),
                ),
                running_jobs=tuple(running),
                # render_tasks holds the post-stop exports and every job task
                background_tasks=len(app.state.render_tasks),
            )
        )

    @app.get("/api/operator/busy")
    async def operator_busy() -> dict[str, Any]:
        reasons = _busy()
        return {"busy": bool(reasons), "reasons": reasons}

    # -- recording -------------------------------------------------------------------------

    def _recording_extra(req: RecordingStartRequest) -> dict[str, Any]:
        from flir_research_interface.analysis.calibration import load_alignment
        from flir_research_interface.users import current_user

        extra: dict[str, Any] = {}
        prof = _active_profile()
        extra["profile"] = {"name": prof["name"], "marks": [m["label"] for m in prof["marks"]]}
        user = current_user(app.state.experiments_root)
        if user is not None:
            extra["user"] = {"id": user["id"], "name": user["name"]}
        alignment = load_alignment(app.state.experiments_root)
        if alignment:
            extra["visible_alignment"] = alignment
        if req.rois is not None:
            extra["rois"] = _rois_with_labels(req.rois)
        if req.masks:
            extra["masks"] = _parsed_masks(req.masks)
        if req.visible_adjust is not None:
            try:
                stamp = vadj_store.recording_stamp(req.visible_adjust.model_dump())
                extra["visible_adjust"] = stamp
            except ValueError as exc:
                raise HTTPException(400, f"visible_adjust: {exc}") from exc
        return extra

    def _parsed_masks(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from flir_research_interface.analysis.masks import parse_masks

        try:
            return parse_masks(raw)
        except ValueError as exc:
            raise HTTPException(400, f"masks: {exc}") from exc

    def _rois_with_labels(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Validate ROI geometry/optics (parse_rois) and re-attach the operator's names/colors."""
        from flir_research_interface.analysis.series import parse_rois

        try:
            parsed = parse_rois(json.dumps(raw))
        except ValueError as exc:
            raise HTTPException(400, f"rois: {exc}") from exc
        by_id = {r["id"]: r for r in raw}
        for r in parsed:
            src = by_id.get(r["id"], {})
            if isinstance(src.get("name"), str) and src["name"].strip():
                r["name"] = src["name"].strip()[:40]
            if isinstance(src.get("color"), str):
                r["color"] = src["color"]
        return parsed

    app.state.nuc_restore = None
    nuc_settle_s = 2.5  # the A70 freezes its image for ~2 s while it performs a NUC

    def _nuc_hold_begin(svc: AcquisitionService, *, nuc_first: bool) -> dict[str, Any] | None:
        """NUC now (optional), then NUCMode=Off; metadata block, or None if unsupported."""
        try:
            before = svc.backend.camera_info().get("nuc_mode")
        except Exception:  # noqa: BLE001 - a backend without the node just skips the hold
            return None
        if before is None:
            return None
        did_nuc = False
        if nuc_first and before != "Off":
            try:
                svc.backend.execute("NUCAction")
                did_nuc = True
                if getattr(svc.backend, "name", "") == "spinnaker":
                    time.sleep(nuc_settle_s)
            except Exception:  # noqa: BLE001
                logger.exception("pre-record NUC failed; continuing")
        try:
            svc.backend.set_parameters({"NUCMode": "Off"})
        except Exception:  # noqa: BLE001
            logger.exception("could not set NUCMode=Off; recording without the hold")
            return None
        app.state.nuc_restore = before
        return {"mode_before": before, "nuc_before_start": did_nuc}

    def _nuc_hold_end() -> None:
        before = app.state.nuc_restore
        app.state.nuc_restore = None
        svc = service()
        if before is None or svc is None:
            return
        try:
            svc.backend.set_parameters({"NUCMode": before})
        except Exception:  # noqa: BLE001
            logger.exception("could not restore NUCMode=%s", before)

    def _recording_collection() -> str:
        """The selected collection to record into; 409 when nothing (or Unsorted) is selected.

        A collection that exists only on the unplugged drive is allowed: the run is written to
        ``<root>/<collection>/`` on the Mac, which the Recorder creates when missing.
        """
        selected = load_selection(Path(app.state.experiments_root))
        if not selected:  # None (nothing selected) or "" (Unsorted)
            raise HTTPException(409, "pick a collection before recording")
        return selected

    async def _start_recording(
        req: RecordingStartRequest,
        *,
        collection: str,
        attach_service: bool = True,
        nuc_first: bool = True,
    ) -> tuple[Recorder, Path, dict[str, Any]]:
        svc = service()
        if svc is None or svc.state != ServiceState.ACQUIRING:
            raise HTTPException(409, "camera is not acquiring")
        if recorder() is not None and recorder().state == RecorderState.RECORDING:  # type: ignore[union-attr]
            raise HTTPException(409, "already recording")
        extra = _recording_extra(req)
        from flir_research_interface.analysis.series import clear_series_cache

        clear_series_cache()
        hold = None
        if req.nuc_hold and app.state.nuc_restore is None:
            hold = await run_in_threadpool(_nuc_hold_begin, svc, nuc_first=nuc_first)
        elif req.nuc_hold and app.state.nuc_restore is not None:  # armed: held since arm time
            hold = {"mode_before": app.state.nuc_restore, "nuc_before_start": False}
        if hold is not None:
            extra["nuc_hold"] = hold
        rec = Recorder(
            svc if attach_service else None,
            experiments_root=Path(app.state.experiments_root) / collection,
            min_free_gb=app.state.min_free_gb,
            every_nth=req.every_nth,
            transport_stats=svc.backend.transport_stats,
        )
        kwargs: dict[str, Any] = {
            "name": req.name,
            "metadata": req.metadata,
            "extra": extra or None,
        }
        if not attach_service:
            kwargs["camera_info"] = await run_in_threadpool(svc.backend.camera_info)
        try:
            exp_dir = await run_in_threadpool(rec.start, **kwargs)
        except RuntimeError as exc:
            raise HTTPException(507 if "free space" in str(exc) else 400, str(exc)) from exc
        app.state.recorder = rec
        if hold is not None and hold.get("nuc_before_start"):
            rec.note_event("nuc", {"reason": "pre-record", "requested_by": "nuc_hold"})
        visible: dict[str, Any] = {"state": "idle"}
        if req.visible:
            if visible_factory is None:
                visible = _visible_status()
            else:
                vis = visible_factory()
                try:
                    visible = await run_in_threadpool(vis.start, exp_dir)
                    app.state.visible = vis
                except Exception as exc:  # noqa: BLE001 - the thermal recording must proceed
                    logger.exception("visible recorder failed to start")
                    visible = {"state": "error", "error": str(exc)}
                    rec.note_event("visible_error", {"error": str(exc)})
        return rec, exp_dir, visible

    @app.post("/api/recording/start")
    async def recording_start(req: RecordingStartRequest) -> dict[str, Any]:
        if app.state.armer is not None:
            raise HTTPException(409, "a recording is armed; disarm it or let the trigger start it")
        collection = _recording_collection()
        rec, exp_dir, visible = await _start_recording(req, collection=collection)
        return {"state": rec.state.value, "experiment_dir": str(exp_dir), "visible": visible}

    # -- M11: armed recording ------------------------------------------------------------------

    app.state.armer = None
    app.state.arm_task = None
    app.state.arm_req = None
    app.state.arm_collection = None  # the selection at arm time; the armed start records into it

    async def _arm_loop() -> None:
        from flir_research_interface.recording.arm import Armer

        try:
            while True:
                await asyncio.sleep(0.05)
                armer: Armer | None = app.state.armer
                if armer is None:
                    return
                action = armer.take_pending()
                if action == "start":
                    req: ArmRequest = app.state.arm_req
                    try:
                        rec, _exp_dir, _vis = await _start_recording(
                            req,
                            collection=app.state.arm_collection,
                            attach_service=False,
                            nuc_first=False,
                        )
                    except HTTPException as exc:
                        logger.error("armed start failed: %s", exc.detail)
                        _disarm()
                        _nuc_hold_end()
                        return
                    pre = armer.attach(rec)
                    rf_meta = app.state.rf_link_pending if armer.spec.start.kind == "rf" else None
                    app.state.rf_link_pending = None
                    rec.note_event(
                        "trigger",
                        {
                            "start": armer.spec.start.__dict__,
                            "end": armer.spec.end.__dict__,
                            "pretrigger_frames": pre,
                            "watched_value": armer.last_value,
                            "frame_id": armer.started_frame_id,
                            **({"rf": rf_meta} if rf_meta else {}),
                        },
                    )
                    if rf_meta is not None:  # mark the RF-on edge that started this run
                        fw = rf_meta.get("forward_w")
                        rec.note_event("annotation", {
                            "name": "RF ON",
                            "note": f"{fw:.1f} W" if isinstance(fw, int | float) else "",
                        })
                elif action == "stop":
                    live = armer.detach()
                    if live is not None:
                        live.note_event(
                            "trigger_end",
                            {
                                "reason": armer.machine.reason,
                                "watched_value": armer.last_value,
                                "frame_id": armer.ended_frame_id,
                            },
                        )
                        await _finalize_recording()
                    _disarm()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("arm loop failed")
            _disarm()

    def _disarm() -> None:
        armer = app.state.armer
        svc = service()
        if armer is not None and svc is not None:
            svc.remove_listener(armer.on_frame)
        app.state.armer = None
        app.state.arm_req = None
        app.state.arm_collection = None

    @app.post("/api/recording/arm")
    async def recording_arm(req: ArmRequest) -> dict[str, Any]:
        from flir_research_interface.analysis.series import parse_rois
        from flir_research_interface.recording.arm import Armer
        from flir_research_interface.recording.trigger import parse_trigger

        svc = service()
        if svc is None or svc.state != ServiceState.ACQUIRING:
            raise HTTPException(409, "camera is not acquiring")
        if app.state.armer is not None:
            raise HTTPException(409, "already armed")
        if recorder() is not None and recorder().state == RecorderState.RECORDING:  # type: ignore[union-attr]
            raise HTTPException(409, "already recording")
        collection = _recording_collection()
        try:
            spec = parse_trigger(req.trigger)
            rois = parse_rois(json.dumps(req.rois)) if req.rois else []
        except ValueError as exc:
            raise HTTPException(400, f"trigger: {exc}") from exc
        smart_ids = {r["id"] for r in rois if r["kind"] == "smart"}
        if {spec.start.roi, spec.end.roi} & smart_ids:  # spec §7a: no smart trigger ROIs
            raise HTTPException(400, "trigger: a smart ROI cannot be the trigger ROI")
        _recording_extra(req)  # validate the rest now, not when the trigger fires
        # Ring sizing: the measured rate is unreliable right after connect, so never assume
        # fewer than 60 fps (A70 max is 30; 2 s at 60 fps of 640x480 uint16 is ~74 MB).
        fps = float(svc.stats().get("camera_fps") or 0)
        armer = Armer(spec, rois, fps_hint=max(fps, 60.0))
        if req.nuc_hold:
            await run_in_threadpool(_nuc_hold_begin, svc, nuc_first=True)
        app.state.armer = armer
        app.state.arm_req = req
        app.state.arm_collection = collection
        svc.add_listener(armer.on_frame)
        app.state.arm_task = asyncio.create_task(_arm_loop())
        return {"state": "armed", "armed": armer.status()}

    @app.post("/api/recording/disarm")
    async def recording_disarm() -> dict[str, Any]:
        armer = app.state.armer
        if armer is None:
            raise HTTPException(409, "not armed")
        rec = armer.detach()
        _disarm()
        task = app.state.arm_task
        if task is not None:
            task.cancel()
            app.state.arm_task = None
        if rec is not None:  # disarmed mid-recording: finish the recording cleanly
            rec.note_event("trigger_end", {"reason": "disarmed"})
            manifest = await _finalize_recording()
            return {"state": "idle", "manifest": manifest}
        _nuc_hold_end()
        return {"state": "idle"}

    @app.post("/api/recording/arm/start")
    async def recording_arm_start() -> dict[str, Any]:
        """Manual start of an armed recording (start kind 'manual', or to override a trigger)."""
        armer = app.state.armer
        if armer is None or not armer.manual_start():
            raise HTTPException(409, "not armed, or already started")
        return {"state": "starting"}

    @app.post("/api/recording/stop")
    async def recording_stop() -> dict[str, Any]:
        rec = recorder()
        if rec is None:
            raise HTTPException(409, "not recording")
        manifest = await _finalize_recording()
        return manifest or {"state": RecorderState.IDLE.value}

    @app.post("/api/recording/event")
    def recording_event(req: EventRequest) -> dict[str, Any]:
        """Operator mark (RF ON/OFF, note…) stamped with the last recorded frame id (§ M8)."""
        rec = recorder()
        if rec is None or rec.state != RecorderState.RECORDING:
            raise HTTPException(409, "not recording")
        name = req.name.strip()
        if not name:
            raise HTTPException(400, "event name is required")
        data: dict[str, Any] = {"name": name}
        if req.note:
            data["note"] = req.note
        return rec.note_event("annotation", data)

    @app.get("/api/recording/status")
    def recording_status() -> dict[str, Any]:
        rec = recorder()
        root: Path = app.state.experiments_root
        armer = app.state.armer
        if rec is None and armer is not None:
            probe = root if root.exists() else root.parent
            free = shutil.disk_usage(probe).free / 1e9 if probe.exists() else None
            return {
                "state": "armed",
                "armed": armer.status(),
                "collection": app.state.arm_collection,
                "experiments_root": str(root),
                "free_space_gb": free,
                "min_free_gb": app.state.min_free_gb,
                "visible": _visible_status(),
            }
        if rec is None:
            probe = root if root.exists() else root.parent
            free = shutil.disk_usage(probe).free / 1e9 if probe.exists() else None
            return {
                "state": RecorderState.IDLE.value,
                "collection": load_selection(root),  # None or "" means Record is refused
                "experiments_root": str(root),
                "free_space_gb": free,
                "min_free_gb": app.state.min_free_gb,
                "visible": _visible_status(),
            }
        st = rec.stats()
        exp_dir = st.get("experiment_dir")
        # the live run's folder is <root>/<collection>/<run>
        st["collection"] = Path(exp_dir).parent.name if exp_dir else None
        st["visible"] = _visible_status()
        return st

    app.state.dir_sizes = DirSizeCache()

    def _dir_size(path: Path) -> int:
        """Bytes in a run folder, reused until the folder changes (see dir_size.py); the run being
        recorded grows files in place, so it is always measured afresh."""
        rec: Recorder | None = getattr(app.state, "recorder", None)  # set by the lifespan
        live = (
            rec is not None and rec.experiment_dir is not None
            and rec.experiment_dir.resolve() == path.resolve()
        )
        return int(app.state.dir_sizes.size(path, fresh=live))

    def _roots() -> list[tuple[str, Path]]:
        """(library, root) pairs to resolve runs in: always local, plus the drive when mounted."""
        roots: list[tuple[str, Path]] = [("local", Path(app.state.experiments_root))]
        drive = storage.connected_drive(app.state.experiments_root)  # None when unplugged
        if drive:
            roots.append(("drive", Path(drive["root"])))
        return roots

    def _scoped_roots(
        collection: str | None,
    ) -> list[tuple[str, Path, list[str] | None, str | None]]:
        """(library, dir to list, child-name filter, collection) per root for a listing scope.

        ``None`` means the selected collection; ``""`` (or nothing selected) is the top level,
        filtered to run folders; a name is that folder in each root.
        """
        base = Path(app.state.experiments_root)
        if collection is None:
            collection = load_selection(base) or ""
        if collection:
            err = collection_name_error(collection)
            if err:
                raise HTTPException(400, err)
            return [(lib, root / collection, None, collection) for lib, root in _roots()]
        return [(lib, root, list(scan_root(root).runs), None) for lib, root in _roots()]

    @app.get("/api/experiments")
    def experiments(collection: str | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        local_root = app.state.experiments_root
        scoped = _scoped_roots(collection)
        listed = scoped[0][3]  # the listed collection (None = top level); the same for every root
        for lib, root, names, coll in scoped:
            for it in list_experiments(root, library=lib, names=names):
                run_dir = root / str(it.get("name", ""))
                it["size_bytes"] = _dir_size(run_dir)
                it.update(labels_mod.read_labels(run_dir))  # starred + tags
                it["collection"] = coll
                it["export"] = _export_info(run_dir) if lib == "local" else None
                items.append(it)
        drive_root = next((r for lib, r in _roots() if lib == "drive"), None)
        if drive_root is not None:  # connected: remember what is on it for when it is unplugged
            storage.remember_drive_runs(
                local_root, [it for it in items if it.get("library") == "drive"],
                label=drive_root.parent.name, collection=listed,
            )
        elif storage.load_storage_config(local_root)["drive"]:
            here = {(it.get("collection"), str(it.get("name"))) for it in items}
            items += [
                r for r in storage.offline_runs(local_root, collection=listed)
                if (r["collection"], r["name"]) not in here
            ]
        # newest first across both libraries (names are timestamped)
        items.sort(key=lambda e: str(e.get("name", "")), reverse=True)
        return items

    @app.get("/api/experiments/summary")
    def experiments_summary(collection: str | None = None) -> dict[str, Any]:
        """Runs on disk and how much of the disk they use (for the experiments page header)."""
        root: Path = app.state.experiments_root
        dirs: list[Path] = []
        for lib, d, names, _coll in _scoped_roots(collection):
            if lib == "local" and d.is_dir():
                dirs = [p for p in d.iterdir() if p.is_dir() and (names is None or p.name in names)]
        probe = root if root.exists() else root.parent
        free = shutil.disk_usage(probe).free / 1e9 if probe.exists() else 0.0
        return {
            "count": len(dirs),
            "size_bytes": sum(_dir_size(d) for d in dirs),
            "free_space_gb": float(free),
            "experiments_root": str(root),
        }

    def _resolve(q: RunQuery, library: str | None = None) -> tuple[RunRef, Path]:
        """A run's reference and folder. An explicit ``q.collection`` ("" = top level) is looked
        up in that folder of each root, local first. An omitted one is the legacy unique lookup
        over the top level and every collection of every root: the same name in two or more
        collections is 409 (pass ``?collection=``). ``library`` restricts the roots searched."""
        if run_name_error(q.name):
            raise HTTPException(400, "invalid experiment name")
        roots = _roots()
        if library is not None:
            roots = [(lib, r) for lib, r in roots if lib == library]
            if not roots:
                raise HTTPException(404, f"library {library!r} is not available")
        if q.collection is not None:
            refs = [RunRef(q.collection or None, q.name)]
        else:
            refs = [RunRef(None, q.name)]
            for _lib, root in roots:
                refs += [RunRef(c, q.name) for c in scan_root(root).collections]
        found: list[tuple[RunRef, Path]] = []
        for _lib, root in roots:
            for ref in refs:
                d = root / ref.rel()
                if not d.is_dir():
                    continue
                if not contained(root, d):  # a symlink escaping the root
                    raise HTTPException(400, "experiment path is outside the experiments root")
                found.append((ref, d))
        distinct = sorted({ref for ref, _d in found}, key=lambda r: r.collection or "")
        if len(distinct) > 1:
            names = ", ".join(r.collection or "top level" for r in distinct)
            raise HTTPException(
                409,
                f"{q.name} exists in more than one collection ({names}); pass ?collection=",
            )
        if not found:
            where = f" in {library}" if library is not None else ""
            raise HTTPException(404, f"experiment {q.name!r} not found{where}")
        return found[0]

    def _exp_dir(q: RunQuery) -> Path:
        return _resolve(q)[1]

    def _job_key(q: RunQuery) -> str:
        """The key of this run's job records and render lock (``RunRef.key``)."""
        if q.collection is not None:
            return RunRef(q.collection or None, q.name).key
        try:
            return _resolve(q)[0].key
        except HTTPException as exc:
            if exc.status_code == 404:
                return q.name
            raise

    def _dir_key(exp_dir: Path) -> str:
        """``RunRef.key`` for a run folder (post-stop exports and stored smart ROI computes)."""
        return RunRef.from_dir(exp_dir, [r for _lib, r in _roots()]).key

    def _pinned(ref: RunRef) -> RunQuery:
        """An explicit query for a resolved run, so later re-resolution finds exactly it."""
        return RunQuery(ref.name, ref.collection or "")

    register_smart_roi_routes(app, _exp_dir, _job_key)

    def _recording_or_armed() -> bool:
        """The collection picker is locked while this is True."""
        rec: Recorder | None = getattr(app.state, "recorder", None)  # set by the lifespan
        recording = rec is not None and rec.state == RecorderState.RECORDING
        return recording or app.state.armer is not None

    register_collections_routes(app, _roots, _recording_or_armed, _busy)
    register_users_routes(
        app,
        lambda: Path(app.state.experiments_root),
        _recording_or_armed,
        lambda: dict(_roots()).get("drive"),
    )

    # -- auto-offload: finished runs move to the SSD by themselves (offload.py) -----------------

    def _offload_idle() -> bool:
        """No recording, arm, finalize or closed-loop session: the camera and the SSD share the
        USB hub, so copies wait until the bench is quiet."""
        from flir_research_interface.rf_status import rf_engaged

        rec = recorder()
        return not (
            (rec is not None and rec.state == RecorderState.RECORDING)
            or app.state.armer is not None
            or app.state.finalizing or app.state.stopping_dirs
            or rf_engaged(app.state.control_last, app.state.rf_link_last_event,
                          datetime.now(timezone.utc))
        )

    def _offload_run_busy(run_dir: Path) -> bool:
        here = run_dir.resolve()
        if here in app.state.exporting or here in app.state.stopping_dirs:
            return True
        return run_dir.is_dir() and app.state.render_locks.get(_dir_key(run_dir)).locked()

    async def _offload_move(src: Path, dst_parent: Path) -> None:
        """The same verified move as the Offload button, recorded in move_jobs (so the busy
        check and the run's move status see it)."""
        key = _dir_key(src)
        job: dict[str, Any] = {"state": "running", "to": "drive", "done": 0, "total": 0,
                               "error": None, "full_verify": True, "auto": True}
        app.state.move_jobs[key] = job

        def _cb(done: int, total: int) -> None:
            job["done"], job["total"] = done, total

        await run_in_threadpool(storage.adopt_marker, app.state.experiments_root)
        try:
            async with app.state.render_locks.get(key):
                await run_in_threadpool(
                    lambda: storage.move_experiment(src, dst_parent, on_progress=_cb)
                )
            job["state"] = "done"
        except Exception as exc:
            job["state"], job["error"] = "error", str(exc)
            raise

    def _export_info(run_dir: Path) -> dict[str, Any] | None:
        """The run's post-stop export step (``index`` of ``steps``), its frames ``done`` of
        ``total`` (0 when the step has no count) and ``elapsed_s`` in it; None if not exporting."""
        prog = app.state.export_progress.get(run_dir.resolve())
        if not prog:
            return None
        out = {k: v for k, v in prog.items() if k != "started"}
        out["elapsed_s"] = round(time.monotonic() - prog.get("started", time.monotonic()), 1)
        return out

    def _skip_video(run_dir: Path) -> bool:
        """Skip the post-stop video render of a run whose exports are still running (the one in
        progress stops, a later one never starts). False when nothing is exporting for it."""
        here = run_dir.resolve()
        if here not in app.state.exporting:
            return False
        app.state.skip_video.add(here)
        return True

    app.state.offload_queue, app.state.offload_sweep = register_offload_routes(
        app,
        lambda: Path(app.state.experiments_root),
        lambda: dict(_roots()).get("drive"),
        _offload_idle,
        _offload_run_busy,
        _offload_move,
        export_info=_export_info,
        skip_video=_skip_video,
    )

    async def _offload_loop() -> None:
        """Retry queued runs every ``offload_interval_s`` (the SSD came back, a recording ended)."""
        while True:
            await asyncio.sleep(offload_interval_s)
            try:
                await app.state.offload_sweep()
            except Exception:  # noqa: BLE001 - never let the timer die
                logger.exception("auto-offload sweep failed")

    # -- external-drive storage (offload) ------------------------------------------------------

    @app.get("/api/storage/volumes")
    def storage_volumes() -> list[dict[str, Any]]:
        """External drives that can be registered as the offload target (filtered, writable)."""
        drives = storage.selectable_drives(sys.platform)
        cfg = storage.connected_drive(app.state.experiments_root)
        registered = cfg["mount"] if cfg else None
        for d in drives:
            d["is_registered"] = d["mount"] == registered
        return drives

    def _storage_state() -> dict[str, Any]:
        root: Path = app.state.experiments_root
        probe = root if root.exists() else root.parent
        local = {
            "root": str(root),
            "free_bytes": int(shutil.disk_usage(probe).free) if probe.exists() else 0,
            "total_bytes": int(shutil.disk_usage(probe).total) if probe.exists() else 0,
        }
        drive = storage.load_storage_config(root)["drive"]
        live = storage.connected_drive(root)
        drive_info = None
        if drive:
            drive_info = {**drive, **(live or {}), "connected": live is not None}
            if live:
                du = shutil.disk_usage(live["mount"])
                drive_info["free_bytes"], drive_info["total_bytes"] = int(du.free), int(du.total)
        return {"local": local, "drive": drive_info}

    @app.get("/api/storage")
    def storage_state() -> dict[str, Any]:
        return _storage_state()

    @app.put("/api/storage/drive")
    def storage_register(req: RegisterDriveRequest) -> dict[str, Any]:
        try:
            storage.register_drive(app.state.experiments_root, req.mount)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return _storage_state()

    @app.delete("/api/storage/drive")
    def storage_forget() -> dict[str, Any]:
        storage.forget_drive(app.state.experiments_root)
        return _storage_state()

    @app.post("/api/experiments/{name}/move")
    async def move_experiment_route(run: RunDep, req: MoveRequest) -> dict[str, Any]:
        """Offload a run to the drive (``to:"drive"``) or bring it back (``to:"local"``).

        Copy → verify → delete-source, in the background; poll ``…/move/status``. Guarded by the
        per-run render lock so a move never races a render/regenerate of the same run.
        """
        if req.to not in ("drive", "local"):
            raise HTTPException(400, "to must be 'drive' or 'local'")
        rec = recorder()
        ref, src = _resolve(run)  # 404 if unknown
        key = ref.key
        if (
            rec is not None
            and rec.experiment_dir is not None
            and rec.experiment_dir.resolve() == src.resolve()
        ):
            raise HTTPException(409, "this run is being recorded right now")
        existing: dict[str, Any] | None = app.state.move_jobs.get(key)
        if existing is not None and existing["state"] == "running":
            return existing
        cfg = storage.connected_drive(app.state.experiments_root)
        if not cfg:
            raise HTTPException(409, "no external drive is connected; register one first")
        await run_in_threadpool(storage.adopt_marker, app.state.experiments_root)
        lib_root = Path(cfg["root"]) if req.to == "drive" else Path(app.state.experiments_root)
        if contained(lib_root, src):
            raise HTTPException(409, f"{run.name} is already on the {req.to} storage")
        dst_root = lib_root / ref.collection if ref.collection else lib_root  # keep the collection
        if storage.destination_clash(dst_root, ref.name) is not None:  # before any copy (exFAT)
            raise HTTPException(409, _clash_message(ref.collection, req.to, ref.name))

        job: dict[str, Any] = {
            "state": "running", "to": req.to, "done": 0, "total": 0, "error": None,
            "full_verify": req.full_verify,
        }
        app.state.move_jobs[key] = job

        def _work() -> None:
            def _cb(done: int, total: int) -> None:
                job["done"], job["total"] = done, total

            storage.move_experiment(
                src, dst_root, on_progress=_cb, full_verify=req.full_verify
            )

        async def _job() -> None:
            try:
                async with app.state.render_locks.get(key):
                    await run_in_threadpool(_work)
                job["state"] = "done"
            except ValueError as exc:  # not enough space
                job["state"], job["error"] = "error", str(exc)
            except Exception as exc:  # noqa: BLE001 - surface to the poller; source is left intact
                job["state"], job["error"] = "error", str(exc)
                logger.exception("move failed for %s", key)

        task = asyncio.create_task(_job())
        app.state.render_tasks.add(task)
        task.add_done_callback(app.state.render_tasks.discard)
        return job

    def _clash_message(collection: str | None, library: str, name: str) -> str:
        where = "the drive" if library == "drive" else "this Mac"
        return (
            f"{collection or 'Unsorted'} on {where} already has a run named {name}; "
            "nothing was moved"
        )

    def _run_busy(key: str, run_dir: Path, dst_key: str) -> str | None:
        """Why this run cannot be renamed to ``dst_key`` right now, else None."""
        rec = recorder()
        here = run_dir.resolve()
        rec_dir = rec.experiment_dir if rec is not None else None
        if rec_dir is not None and rec_dir.resolve() == here:
            return "this run is being recorded right now"
        if here in app.state.stopping_dirs:
            return "this run is still finishing its recording; try again shortly"
        busy = "this run is busy (a render, export or move is running); try again shortly"
        if app.state.render_locks.get(key).locked():
            return busy
        for jobs in _job_tables().values():
            for k, job in list(jobs.items()):
                run_key = k[0] if isinstance(k, tuple) else k
                if run_key == key and job.get("state") == "running":
                    return busy
        dst_move = app.state.move_jobs.get(dst_key)
        if dst_move is not None and dst_move.get("state") == "running":
            return f"a move into {dst_key} is running; try again when it finishes"
        return None

    @app.post("/api/experiments/{name}/collection")
    async def move_into_collection_route(
        run: RunDep, req: CollectionMoveRequest
    ) -> dict[str, Any]:
        """Rename a run into another collection of the same library (``to: ""`` = Unsorted).

        Same-volume rename only; refused while the run is recording or has a job running, and
        when the target already has a run with this name. No ``await`` between the busy check and
        the rename, so no job can start for this run in between (all jobs start on the loop).
        """
        if req.to:
            err = collection_name_error(req.to)
            if err:
                raise HTTPException(400, err)
        ref, src = _resolve(run, req.library)
        if (req.to or None) == ref.collection:
            raise HTTPException(400, f"already in {req.to or 'Unsorted'}")
        busy = _run_busy(ref.key, src, RunRef(req.to or None, ref.name).key)
        if busy is not None:
            raise HTTPException(409, busy)
        lib, root = next((lib, r) for lib, r in _roots() if contained(r, src))
        try:
            storage.move_into_collection(src, root, req.to or None)
        except storage.CollectionClashError as exc:
            raise HTTPException(409, _clash_message(req.to or None, lib, ref.name)) from exc
        except OSError as exc:  # e.g. EXDEV: never fall back to a copy
            raise HTTPException(500, f"could not move {ref.name}: {exc}") from exc
        if lib == "drive":  # keep the offline view right even if only the source is re-listed
            storage.move_index_entry(
                app.state.experiments_root, ref.name, ref.collection, req.to or None, root
            )
        return {"collection": req.to or None, "name": ref.name}

    @app.get("/api/experiments/{name}/move/status")
    def move_status(run: RunDep) -> dict[str, Any]:
        return app.state.move_jobs.get(_job_key(run)) or {"state": "idle"}

    def _exp_dir_in(q: RunQuery, library: str | None) -> Path:
        """Resolve a run's folder in a specific library (a run can exist on both local and drive,
        with independent sidecars); ``None`` falls back to local-first ``_exp_dir``."""
        return _resolve(q, library)[1]

    @app.put("/api/experiments/{name}/labels")
    def set_labels(run: RunDep, req: LabelsRequest) -> dict[str, Any]:
        d = _exp_dir_in(run, req.library)
        extra = {k: getattr(req, k) for k in ("title", "notes") if k in req.model_fields_set}
        return labels_mod.write_labels(d, starred=req.starred, tags=req.tags, **extra)

    @app.put("/api/experiments/{name}/visible-adjust")
    def set_visible_adjust(run: RunDep, req: VisibleAdjustRequest) -> dict[str, Any]:
        d = _exp_dir_in(run, req.library)
        try:
            return vadj_store.write_sidecar(d, req.model_dump(exclude={"library"}))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/api/experiments/{name}/visible-adjust")
    def clear_visible_adjust(run: RunDep, library: str | None = None) -> dict[str, Any]:
        return {"removed": vadj_store.delete_sidecar(_exp_dir_in(run, library))}

    def _open(q: RunQuery) -> ExperimentReader:
        d = _exp_dir(q)
        try:
            return ExperimentReader(d)
        except (FileNotFoundError, KeyError, ValueError) as exc:
            raise HTTPException(404, f"experiment {q.name!r} is not readable: {exc}") from exc

    def _reveal(path: Path) -> dict[str, Any]:
        if not any(contained(root, path) for _lib, root in _roots()):
            raise HTTPException(400, "path is outside the experiments roots")
        res = reveal(path.resolve(), runner=app.state.reveal_runner)
        if not res["ok"] and "no file manager" in res.get("error", ""):
            raise HTTPException(501, res["error"])
        return res

    @app.post("/api/experiments/reveal-root")
    def reveal_root() -> dict[str, Any]:
        root: Path = app.state.experiments_root
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(500, f"cannot create experiments root: {exc}") from exc
        return _reveal(root)

    @app.post("/api/experiments/{name}/reveal")
    def reveal_experiment(run: RunDep) -> dict[str, Any]:
        return _reveal(_exp_dir(run))

    def _visible_sample_json(run: Path, file: str = "visible_sample.json") -> dict[str, Any] | None:
        """The parsed exports/visible_sample.json (or ``file``); None if absent, unreadable or not
        an object (a half-written or hand-edited file must never break the info endpoint)."""
        try:
            data = json.loads((run / "exports" / file).read_text())
        except (OSError, ValueError):  # missing, unreadable, not UTF-8 or not JSON
            return None
        return data if isinstance(data, dict) else None

    @app.get("/api/experiments/{name}")
    def experiment_info(run: RunDep) -> dict[str, Any]:
        r = _open(run)
        info = r.info()
        info["size_bytes"] = _dir_size(r.path)
        exp_dir = r.path / "exports"
        info["exports"] = (
            sorted(
                (
                    {"name": p.name, "bytes": p.stat().st_size}
                    for p in exp_dir.iterdir()
                    if p.is_file()
                    and not p.name.startswith(".")
                    and not p.name.endswith((".part.mp4", ".part"))  # being written
                ),
                key=lambda e: str(e["name"]),
            )
            if exp_dir.is_dir()
            else []
        )
        info["events"] = r.events
        info["visible_sample"] = _visible_sample_json(r.path)
        info["visible_sample_adjusted"] = _visible_sample_json(
            r.path, "visible_sample_adjusted.json"
        )
        info["visible_range"] = full_range.visible_range(r.path, full_range.resolve_ffmpeg())
        values, source = vadj_store.effective_adjust(r.path, r.metadata)
        info["visible_adjust"] = {**values, "source": source}
        info["visible_adjust_recorded"] = r.metadata.get("visible_adjust")
        return info

    @app.get("/api/experiments/{name}/timeline")
    def experiment_timeline(run: RunDep) -> dict[str, list[Any]]:
        return _open(run).timeline()

    @app.get("/api/experiments/{name}/control")
    def experiment_control(run: RunDep) -> dict[str, Any]:
        """The run's control/telemetry trace (RF power etc.) on the relative time axis, aligned to
        the thermal frames by frame_id, for overlaying on the ROI-temperature plot. Reads the
        frame-stamped ``control`` events from events.json; empty when the run has none."""
        from flir_research_interface.analysis.control_series import control_series_from_rows

        reader = _open(run)
        events_path = reader.path / "events.json"
        if not events_path.is_file():
            return {"t_s": []}
        try:
            events = json.loads(events_path.read_text())
        except (OSError, ValueError):
            return {"t_s": []}
        rows = [e for e in events if isinstance(e, dict) and e.get("type") == "control"]
        return control_series_from_rows(rows, reader.timeline())

    @app.patch("/api/experiments/{name}/metadata")
    def experiment_metadata_patch(run: RunDep, req: MetadataPatch) -> dict[str, Any]:
        """Edit operator fields after the fact; camera/conversion blocks stay as recorded."""
        from flir_research_interface.recording.metadata import patch_experiment_metadata

        if not isinstance(req.experiment, dict):
            raise HTTPException(400, "experiment must be an object of field: value")
        d = _exp_dir(run)
        try:
            return patch_experiment_metadata(d, req.experiment)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.put("/api/experiments/{name}/rois")
    def experiment_rois_put(run: RunDep, req: RoisRequest) -> dict[str, Any]:
        """Persist the ROIs from playback into the recording so derived exports can match them.

        The store's counts are never touched — only ``metadata.json['rois']``. Geometry and
        per-ROI optics (emissivity / reflected / distance) are validated by ``parse_rois``.
        """
        from flir_research_interface.recording.metadata import set_experiment_rois

        d = _exp_dir(run)
        rois = _rois_with_labels(req.rois)
        try:
            set_experiment_rois(d, rois)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"rois": len(rois)}

    @app.put("/api/experiments/{name}/masks")
    def experiment_masks_put(run: RunDep, req: MasksRequest) -> dict[str, Any]:
        """Persist the run's region masks edited in playback (``metadata.json['masks']`` only)."""
        from flir_research_interface.recording.metadata import set_experiment_masks

        d = _exp_dir(run)
        masks = _parsed_masks(req.masks)
        try:
            set_experiment_masks(d, masks)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"masks": len(masks)}

    @app.post("/api/experiments/{name}/export/derived")
    async def export_derived_route(
        run: RunDep, video: bool = True, visible_adjusted: bool = False
    ) -> dict[str, Any]:
        """Start (or return) a background regenerate of the ROI-dependent derived files.

        roi_series.csv, README/roi_plot/peak-frame images, the visible sample analysis
        (``exports/visible_sample.*``, close-up videos included) and (unless ``video=false``) the
        ROI-annotated thermal video — from the recording's stored ROIs. ``video=false`` skips only
        the slow ROI-annotated thermal video encode. It does not skip the visible analysis, which
        is rerun either way: 15.8 s on the 10-minute reference run (4 s of it the close-up
        encode). The clean thermal video never depends on the ROIs and is not re-rendered here.
        ``visible_adjusted=true`` then also runs the same analysis on the adjusted video (the
        run's effective visible adjustment) into ``exports/visible_sample_adjusted.*``; the job's
        ``visible_adjusted`` says how it went (``{"status", "reason"}``, ``None`` when not asked),
        and its failure fails neither the raw result nor the job. While a job runs, a repeat POST
        returns it, except that an adjusted request to a job started without one gets 409.
        Returns a job record immediately; poll ``/export/derived/status``. Pair with
        ``PUT /rois`` after editing.
        """
        from flir_research_interface.analysis.thermal_video import render_thermal_video

        ref, _d = _resolve(run)  # 404 early if the run is gone
        key = ref.key
        run = _pinned(ref)  # the background work re-resolves this exact run, never a lookup
        existing: dict[str, Any] | None = app.state.derived_jobs.get(key)
        if existing is not None and existing["state"] == "running":
            if visible_adjusted and not existing.get("visible_adjusted_requested"):
                raise HTTPException(409, "a derived regenerate without the adjusted analysis is "
                                         "running; retry when it is done")
            return existing
        job: dict[str, Any] = {"state": "running", "step": "starting", "done": 0, "total": 0,
                               "exports": None, "error": None, "visible_adjusted": None,
                               "visible_adjusted_requested": visible_adjusted}
        app.state.derived_jobs[key] = job

        def _work() -> list[str]:
            """Regenerate; returns the smart ROI series that failed to compute (the other
            derived files are still written, with that ROI's columns blank)."""
            exp_dir = _exp_dir(run)
            job["step"] = "smart roi series"
            smart_failed = _refresh_smart_rois(exp_dir)
            job["step"] = "roi series"
            _export_roi_series(exp_dir)
            job["step"] = "images"
            _write_run_summary(exp_dir)
            job["step"] = "visible sample"
            try:  # regardless of `video`; optional, so it never costs the ROI video below
                _analyse_visible_sample(exp_dir)
            except Exception:  # noqa: BLE001 - it reports problems itself; this is a backstop
                logger.exception("visible sample analysis failed for %s", exp_dir)
            if visible_adjusted:  # after the raw one, which stays the default result
                job["step"] = "visible sample (adjusted)"
                try:
                    summary = _analyse_visible_sample(exp_dir, adjusted=True)
                    job["visible_adjusted"] = {"status": summary.get("status"),
                                               "reason": summary.get("reason")}
                except Exception as exc:  # noqa: BLE001 - reported on the job, never fatal
                    logger.exception("adjusted visible sample analysis failed for %s", exp_dir)
                    job["visible_adjusted"] = {"status": "failed",
                                               "reason": f"{type(exc).__name__}: {exc}"}
            reader = ExperimentReader(exp_dir)
            if video and reader.metadata.get("rois"):
                job["step"] = "roi video"

                def _cb(done: int, total: int) -> None:
                    job["done"], job["total"] = done, total

                render_thermal_video(reader, with_rois=True, on_progress=_cb)
            return smart_failed

        async def _job() -> None:
            try:
                lock = app.state.render_locks.get(key)
                if lock.locked():  # a post-stop render (or another regenerate) is finishing first
                    job["step"] = "waiting for the current render"
                async with lock:
                    smart_failed = await run_in_threadpool(_work)
                job["exports"] = experiment_info(run)["exports"]
                if smart_failed:  # never "done" with a smart series missing
                    job["step"] = "smart roi series failed"
                    job["error"] = (
                        "; ".join(smart_failed)
                        + " (the other derived files were regenerated; that ROI's columns are"
                        " blank)"
                    )
                    job["state"] = "error"
                    return
                job["step"] = "done"
                job["state"] = "done"
            except Exception as exc:  # noqa: BLE001 - surface the failure to the poller
                job["state"], job["error"] = "error", str(exc)
                logger.exception("derived regenerate failed for %s", key)

        task = asyncio.create_task(_job())
        app.state.render_tasks.add(task)
        task.add_done_callback(app.state.render_tasks.discard)
        return job

    @app.get("/api/experiments/{name}/export/derived/status")
    def export_derived_status(run: RunDep) -> dict[str, Any]:
        """Progress of the current/last derived regenerate for this run (see the POST)."""
        return app.state.derived_jobs.get(_job_key(run)) or {"state": "idle"}

    @app.post("/api/experiments/{name}/export/media")
    async def export_media_route(run: RunDep, req: MediaRequest) -> dict[str, Any]:
        """Start a background media-export render (MP4/GIF of a window with overlays).

        Returns a job record immediately; poll ``/export/media/status``. When ``rois`` is given the
        on-screen ROIs are persisted first (like the derived flow); else the stored ROIs are used.
        """
        from flir_research_interface.analysis.media import MediaOptions, render_clip
        from flir_research_interface.recording.metadata import set_experiment_rois

        ref, d = _resolve(run)
        key = ref.key
        run = _pinned(ref)
        if req.rois is not None:
            set_experiment_rois(d, _rois_with_labels(req.rois))
        existing: dict[str, Any] | None = app.state.media_jobs.get(key)
        if existing is not None and existing["state"] == "running":
            return existing
        job: dict[str, Any] = {"state": "running", "step": "starting", "done": 0, "total": 0,
                               "file": None, "error": None}
        app.state.media_jobs[key] = job
        opts = MediaOptions(
            start=req.start, stop=req.stop, step=req.step, scale=req.scale, speed=req.speed,
            fps=req.fps, fmt=req.fmt, with_rois=req.with_rois, frame_stats=req.frame_stats,
            timestamp=req.timestamp, colorbar=req.colorbar, title=req.title,
            plot_roi=req.plot_roi, plot_rois=tuple(req.plot_rois), plot_stat=req.plot_stat,
            plot_stats=tuple(req.plot_stats), plot_series=_parse_series(req.plot_series),
            overlay_rois=tuple(req.overlay_rois), visible_opacity=req.visible_opacity,
            palette=req.palette, max_mb=req.max_mb, rf_notch=req.rf_notch,
        )

        def _work() -> dict[str, Any]:
            def _cb(done: int, total: int) -> None:
                job["step"], job["done"], job["total"] = "encoding", done, total
            return render_clip(_open(run), opts, on_progress=_cb)

        async def _job() -> None:
            try:
                async with app.state.render_locks.get(key):
                    info = await run_in_threadpool(_work)
                job["file"] = {
                    "name": info["name"], "bytes": info["bytes"], "note": info.get("note"),
                }
                job["step"], job["state"] = "done", "done"
            except (ValueError, RuntimeError) as exc:
                job["state"], job["error"] = "error", str(exc)
            except Exception as exc:  # noqa: BLE001
                job["state"], job["error"] = "error", str(exc)
                logger.exception("media export failed for %s", key)

        task = asyncio.create_task(_job())
        app.state.render_tasks.add(task)
        task.add_done_callback(app.state.render_tasks.discard)
        return job

    @app.get("/api/experiments/{name}/export/media/status")
    def export_media_status(run: RunDep) -> dict[str, Any]:
        return app.state.media_jobs.get(_job_key(run)) or {"state": "idle"}

    def _range_ready(reader: ExperimentReader) -> bool:
        from flir_research_interface.analysis.media import _RANGE_CACHE
        from flir_research_interface.analysis.thermal_video import load_range

        return str(reader.path) in _RANGE_CACHE or load_range(reader) is not None

    @app.post("/api/experiments/{name}/range/compute")
    async def compute_range_route(run: RunDep) -> dict[str, Any]:
        """Precompute the display temperature range — the whole-run frame scan that dominates a
        preview's load time — as a background job with progress, so the editor can show a real
        percentage. Idempotent: returns ``done`` at once when the range is already cached/persisted.
        """
        from flir_research_interface.analysis.media import _cached_range

        ref, _d = _resolve(run)
        key = ref.key
        run = _pinned(ref)
        reader = _open(run)
        n = reader.n_frames
        if _range_ready(reader):
            return {"state": "done", "done": n, "total": n, "error": None}
        existing: dict[str, Any] | None = app.state.range_jobs.get(key)
        if existing is not None and existing["state"] == "running":
            return existing
        job: dict[str, Any] = {"state": "running", "done": 0, "total": n, "error": None}
        app.state.range_jobs[key] = job

        def _work() -> None:
            def _cb(done: int, total: int) -> None:
                job["done"], job["total"] = done, total

            _cached_range(_open(run), on_progress=_cb)

        async def _job() -> None:
            try:
                async with app.state.render_locks.get(key):
                    await run_in_threadpool(_work)
                job["done"], job["state"] = job["total"], "done"
            except Exception as exc:  # noqa: BLE001
                job["state"], job["error"] = "error", str(exc)
                logger.exception("range compute failed for %s", key)

        task = asyncio.create_task(_job())
        app.state.render_tasks.add(task)
        task.add_done_callback(app.state.render_tasks.discard)
        return job

    @app.get("/api/experiments/{name}/range/status")
    def range_status(run: RunDep) -> dict[str, Any]:
        reader = _open(run)
        n = reader.n_frames
        job: dict[str, Any] | None = app.state.range_jobs.get(_job_key(run))
        if job is not None:
            return job
        if _range_ready(reader):
            return {"state": "done", "done": n, "total": n, "error": None}
        return {"state": "idle", "done": 0, "total": n, "error": None}

    @app.get("/api/experiments/{name}/export/media/preview")
    async def export_media_preview(
        run: RunDep, index: int, scale: int = Query(default=1, ge=1, le=4),
        with_rois: bool = True, frame_stats: bool = False, timestamp: bool = True,
        colorbar: bool = True, title: str | None = None,
        plot_roi: int | None = None,
        plot_rois: Annotated[list[int] | None, Query()] = None,
        plot_stats: Annotated[list[str] | None, Query()] = None,
        plot_series: Annotated[list[str] | None, Query()] = None,
        overlay_rois: Annotated[list[int] | None, Query()] = None,
        plot_stat: str = "mean", start: int = 0, stop: int = 0, visible_opacity: float = 0.0,
        palette: str = "inferno", rf_notch: bool = False,
    ) -> Response:
        """One composed frame (same overlays as the export) as PNG for the editor preview."""
        from flir_research_interface.analysis.media import MediaOptions, compose_preview

        opts = MediaOptions(scale=scale, with_rois=with_rois, frame_stats=frame_stats,
                            timestamp=timestamp, colorbar=colorbar, title=title,
                            plot_roi=plot_roi, plot_rois=tuple(plot_rois or ()),
                            plot_stat=plot_stat, plot_stats=tuple(plot_stats or ()),
                            plot_series=_parse_series(plot_series or []),
                            overlay_rois=tuple(overlay_rois or ()),
                            visible_opacity=max(0.0, min(1.0, visible_opacity)), palette=palette,
                            start=start, stop=stop, rf_notch=rf_notch)
        try:
            png = await run_in_threadpool(compose_preview, _open(run), opts, index)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return Response(content=png, media_type="image/png")

    @app.get("/api/experiments/{name}/series")
    async def experiment_series(
        run: RunDep, rois: str, valid: str | None = None, max_points: int = 0
    ) -> dict[str, Any]:
        """ROI values on every frame of a recording (spots: value; areas: min/max/mean/std/n).
        ``valid=lo,hi`` (°C) applies segmentation: pixels outside the range are ignored."""
        from flir_research_interface.analysis.series import parse_rois, roi_series

        try:
            parsed = parse_rois(rois)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        valid_c: tuple[float, float] | None = None
        if valid:
            try:
                lo_s, hi_s = valid.split(",", 1)
                valid_c = (float(lo_s), float(hi_s))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="valid must be 'lo,hi'") from exc
        r = _open(run)
        stride = 1
        if max_points and r.n_frames > max_points:
            stride = -(-r.n_frames // max_points)  # ceil; keeps ~max_points plot points
        out = await run_in_threadpool(
            lambda: roi_series(r, parsed, valid_c=valid_c, stride=stride, cache=True)
        )
        out["events"] = r.events
        return out

    @app.get("/api/experiments/{name}/frames")
    def experiment_frame_block(
        run: RunDep, start: int = 0, count: int = Query(32, ge=1, le=256), rf_notch: bool = False
    ) -> Response:
        """A run of frames in one response: repeated [uint32 length][frame message]. One request
        instead of one per frame keeps playback smooth (block Zarr reads are ~30x cheaper)."""
        r = _open(run)
        if not 0 <= start < r.n_frames:
            raise HTTPException(404, f"frame start {start} out of range [0, {r.n_frames})")
        stop = min(start + count, r.n_frames)
        block = r.counts_block(start, stop)  # one decompression per chunk, not per frame
        parts: list[bytes] = []
        for k in range(stop - start):
            i = start + k
            frame = Frame(
                frame_id=int(r._frame_id[i]),
                device_timestamp_ns=int(r._dev_ts[i]),
                host_timestamp_ns=int(r._host_ts[i]),
                pixel_format=r.pixel_format,
                ir_format=str(r.ir_format or ""),
                counts=block[k],
                incomplete=False,
            )
            msg = encode_frame_message(
                frame,
                extra={"index": i, "n_frames": r.n_frames, "t_s": r.t_s(i), "source": "playback"},
                rf_notch=rf_notch,
            )
            parts.append(struct.pack(">I", len(msg)) + msg)
        return Response(
            content=b"".join(parts),
            media_type="application/octet-stream",
            headers={"x-frame-start": str(start), "x-frame-count": str(stop - start)},
        )

    @app.get("/api/experiments/{name}/frames/{index}")
    def experiment_frame(run: RunDep, index: int, rf_notch: bool = False) -> Response:
        r = _open(run)
        try:
            frame = r.frame(index)
        except IndexError as exc:
            raise HTTPException(404, str(exc)) from exc
        payload = encode_frame_message(
            frame,
            extra={
                "index": index,
                "n_frames": r.n_frames,
                "t_s": r.t_s(index),
                "source": "playback",
            },
            rf_notch=rf_notch,
        )
        return Response(content=payload, media_type="application/octet-stream")

    # -- exports (Milestone 7) ---------------------------------------------------------------

    def _named_file(
        path: Path, run_dir: Path, file: str, media_type: str | None = None
    ) -> Response:
        """Serve a run file inline (still viewable in the browser) but saved as
        ``<display-name label>_<file>`` so downloads say which run they came from."""
        from starlette.responses import FileResponse

        return FileResponse(
            path, media_type=media_type, headers={"Accept-Ranges": "bytes"},
            filename=f"{labels_mod.export_label(run_dir)}_{file}",
            content_disposition_type="inline",
        )

    def _download(data: bytes | str, media_type: str, filename: str) -> Response:
        return Response(
            content=data,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/experiments/{name}/export/series.csv")
    async def export_series_csv(run: RunDep, rois: str) -> Response:
        from flir_research_interface.analysis.export import series_csv
        from flir_research_interface.analysis.series import parse_rois

        try:
            parsed = parse_rois(rois)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        r = _open(run)
        text = await run_in_threadpool(series_csv, r, parsed)
        return _download(text, "text/csv", f"{labels_mod.export_label(r.path)}_series.csv")

    @app.get("/api/experiments/{name}/frames/{index}/export")
    async def export_frame(run: RunDep, index: int, format: str = "csv") -> Response:
        from flir_research_interface.analysis.export import frame_bytes

        r = _open(run)
        try:
            data, media, filename = await run_in_threadpool(frame_bytes, r, index, format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _download(data, media, filename)

    @app.post("/api/experiments/{name}/export/hdf5")
    async def export_hdf5_route(run: RunDep) -> dict[str, Any]:
        from flir_research_interface.analysis.export import export_hdf5

        return await run_in_threadpool(export_hdf5, _open(run))

    @app.delete("/api/experiments/{name}")
    async def delete_experiment(run: RunDep) -> dict[str, str]:
        """Remove a run folder for good (no trash: the acquisition Mac is short of disk)."""
        d = _exp_dir(run)
        rec = recorder()
        if (
            rec is not None
            and rec.experiment_dir is not None
            and rec.experiment_dir.resolve() == d.resolve()
        ):
            raise HTTPException(409, "this run is being recorded right now; stop it first")
        await run_in_threadpool(shutil.rmtree, d)
        logger.warning("deleted experiment %s", d)
        return {"deleted": run.name}

    @app.post("/api/experiments/{name}/export/report")
    async def export_report_route(run: RunDep) -> dict[str, Any]:
        from flir_research_interface.analysis.report import write_report

        return await run_in_threadpool(write_report, _open(run))

    @app.get("/api/experiments/{name}/report.pdf")
    def experiment_report(run: RunDep) -> Response:

        d = _exp_dir(run)
        path = d / "exports" / "report.pdf"
        if not path.is_file():
            raise HTTPException(404, "report not generated yet")
        return _named_file(path, d, "report.pdf", "application/pdf")

    @app.post("/api/experiments/{name}/export/frames")
    async def export_frames_route(run: RunDep, req: FrameRangeRequest) -> dict[str, Any]:
        from flir_research_interface.analysis.export import export_frame_range

        r = _open(run)
        try:
            return await run_in_threadpool(
                export_frame_range, r, req.start, req.stop, req.step, req.format
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/experiments/{name}/export/thermal-video")
    async def export_thermal_video_route(run: RunDep, rois: bool = False) -> dict[str, Any]:
        """Re-render the viewing video; ``?rois=true`` renders the ROI-annotated version."""
        from flir_research_interface.analysis.thermal_video import render_thermal_video

        try:
            reader = _open(run)
            return await run_in_threadpool(lambda: render_thermal_video(reader, with_rois=rois))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/experiments/{name}/exports/{file}")
    def experiment_export_file(run: RunDep, file: str) -> Response:
        """Any derived file from the run's exports/ folder (PNG, MP4, CSV, PDF, zip, TIFF…)."""

        if "/" in file or "\\" in file or file.startswith("."):
            raise HTTPException(400, "invalid file name")
        d = _exp_dir(run)
        path = d / "exports" / file
        if not path.is_file():
            raise HTTPException(404, f"exports/{file} not found")
        return _named_file(path, d, file)

    @app.get("/api/experiments/{name}/exports/clips/{file}")
    def experiment_clip_file(run: RunDep, file: str) -> Response:
        """A media-export clip from the run's exports/clips/ folder (MP4 / GIF)."""
        from starlette.responses import FileResponse

        if "/" in file or "\\" in file or file.startswith("."):
            raise HTTPException(400, "invalid file name")
        path = _exp_dir(run) / "exports" / "clips" / file
        if not path.is_file():
            raise HTTPException(404, f"clips/{file} not found")
        return FileResponse(path, headers={"Accept-Ranges": "bytes"})

    @app.get("/api/experiments/{name}/thermal_preview.mp4")
    def experiment_thermal_video(run: RunDep) -> Response:

        d = _exp_dir(run)
        path = d / "exports" / "thermal_preview.mp4"
        if not path.is_file():
            raise HTTPException(404, "thermal preview video not rendered yet")
        return _named_file(path, d, "thermal_preview.mp4", "video/mp4")

    def _png_response(path: Path, request: Request) -> Response:
        if not path.is_file():
            raise HTTPException(404, f"{path.name} not generated yet")
        data = path.read_bytes()
        etag = f'"{hashlib.sha256(data).hexdigest()}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return Response(
            content=data,
            media_type="image/png",
            headers={"Cache-Control": "no-cache", "ETag": etag},
        )

    def _visible_served(run: Path, file: str) -> tuple[Path, str]:
        """The file to play and its range state: the full-range copy, else the raw recording."""
        copy = full_range.full_range_copy(run, file, full_range.resolve_ffmpeg())
        return (copy, full_range.FULL) if copy else (run / file, full_range.RAW_UNTAGGED)

    @app.get("/api/experiments/{name}/visible.mp4")
    def experiment_visible_video(run: RunDep) -> Response:
        d = _exp_dir(run)
        if not (d / "visible.mp4").is_file():
            raise HTTPException(404, "this recording has no visible video")
        path, state = _visible_served(d, "visible.mp4")
        resp = _named_file(path, d, "visible.mp4", "video/mp4")
        resp.headers["X-Visible-Range"] = state
        return resp

    @app.get("/api/experiments/{name}/visible/{index}")
    def experiment_visible_segment(run: RunDep, index: int) -> Response:
        """One visible segment: 0 is visible.mp4, k > 0 the reconnect after the k-th stream loss."""
        from starlette.responses import FileResponse

        from flir_research_interface.visible.recorder import segment_file

        d = _exp_dir(run)
        file = segment_file(index) if index >= 0 else None
        if file is None or not (d / file).is_file():
            raise HTTPException(404, f"this recording has no visible segment {index}")
        path, state = _visible_served(d, file)
        return FileResponse(
            path, media_type="video/mp4",
            headers={"Accept-Ranges": "bytes", "X-Visible-Range": state},
        )

    @app.get("/api/experiments/{name}/preview.png")
    def experiment_preview(run: RunDep, request: Request) -> Response:
        return _png_response(_exp_dir(run) / "preview.png", request)

    @app.get("/api/experiments/{name}/keyframes.png")
    def experiment_keyframes(run: RunDep, request: Request) -> Response:
        return _png_response(_exp_dir(run) / "keyframes.png", request)

    @app.post("/api/experiments/{name}/previews")
    async def experiment_regenerate_previews(run: RunDep) -> dict[str, Any]:
        from flir_research_interface.analysis.preview import generate_previews

        r = _open(run)
        try:
            return await run_in_threadpool(generate_previews, r.path)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    # -- live frames -----------------------------------------------------------------------

    @app.websocket("/ws/frames")
    async def ws_frames(ws: WebSocket) -> None:
        await ws.accept()
        # ?rf_notch=1: add a display copy with the RF banding removed (raw counts still first)
        notch = ws.query_params.get("rf_notch") in ("1", "true")
        min_interval = 1.0 / app.state.viz_fps if app.state.viz_fps > 0 else 0.0
        last_id: int | None = None
        last_sent = 0.0
        try:
            while True:
                svc = service()
                if svc is None or svc.state != ServiceState.ACQUIRING:
                    await ws.send_json(
                        {"type": "status", "state": svc.state.value if svc else "disconnected"}
                    )
                    await asyncio.sleep(0.5)
                    continue
                frame = await run_in_threadpool(svc.wait_for_frame, after_id=last_id, timeout_s=1.0)
                if frame is None:
                    await ws.send_json({"type": "status", **svc.stats()})
                    continue
                last_id = frame.frame_id
                now = time.monotonic()
                wait = min_interval - (now - last_sent)
                if wait > 0:
                    await asyncio.sleep(wait)
                last_sent = time.monotonic()
                smart = app.state.smart_live.overlays()  # outlines from the camera-thread trackers
                extra = {"smart": smart} if smart else None
                if notch:  # ~10-20 ms of FFT work: off the event loop
                    msg = await run_in_threadpool(
                        encode_frame_message, frame, svc.stats(), extra, rf_notch=True
                    )
                else:
                    msg = encode_frame_message(frame, svc.stats(), extra)
                await ws.send_bytes(msg)
        except WebSocketDisconnect:
            return
        except Exception:  # noqa: BLE001
            logger.exception("websocket frame loop failed")
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass

    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")

    return app


__all__ = ["create_app"]
