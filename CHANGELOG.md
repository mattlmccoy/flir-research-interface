# Changelog

All notable user-visible changes to the FLIR research interface (A70 thermal studio).
Versions follow `backend/pyproject.toml`; each version's date is the date of the commit that set it.
Work committed while the package still read 0.0.1 is grouped under "Before 0.2.0".

## 0.4.76 — 2026-12-18
### Added
- Experiments: a run still finishing its post-stop exports shows a progress bar with the step (e.g. "step 5 of 5: rendering ROI video, 40%") and a time-left estimate, then "done rendering: ready to move" when it finishes

## 0.4.75 — 2026-12-15
### Fixed
- Under RFAM Suite, updating FLIR no longer loses the visible camera's login: the operator reads `.env` from its working folder (the suite's data folder, kept across updates) before the install's `backend/.env`

## 0.4.74 — 2026-12-11
### Changed
- PySpin missing under RFAM Suite: the Setup page says the suite (0.1.25+) installs PySpin when FLIR starts, and no longer suggests the one-line installer, which doesn't apply to a suite copy
- Installers copy the Spinnaker SDK from the lab Dropbox (or FRI_SDK_DIR) instead of a public release (#21)

## 0.4.73 — 2026-12-11
### Changed
- PySpin missing: the Setup page looks in Downloads (and the Spinnaker folder on a Mac) and gives the exact fix: under RFAM Suite, that the suite installs it by itself or where to choose it; standalone, the `uv pip install` command for this Python (#22)
### Internal
- Linux CI installs ffmpeg again, so the video export tests run (#24)

## 0.4.72 — 2026-12-10
### Fixed
- Drive index: moving a collection works on Windows (#20)

## 0.4.71 — 2026-12-10
### Added
- Published as versioned releases that RFAM Suite installs and updates; runs standalone or via RFAM Suite (#16, #17, #18)
### Changed
- Setup page says PySpin is missing from this copy's Python and where to set the wheel, instead of "local copy not found" (#19)
### Fixed
- Windows: the SSD offload copy passes its hash check (lab-storage 0.1.1 opens files in binary mode) (#19)
### Internal
- Windows CI runs the backend the way RFAM Suite does: sync, tests, fri-serve and a health check (#19); UI polish pass

## 0.4.70 — 2026-11-17
### Changed
- Experiments library remembers run sizes instead of reading every file on each listing (faster list)

## 0.4.69 — 2026-11-17
### Changed
- ROI-overlay video after a run is opt-in and skippable, so runs reach the SSD sooner

## 0.4.68 — 2026-11-12
### Added
- Finished runs move to the SSD automatically; Setup > Storage has an auto-move switch, queue and retry
### Fixed
- Smart ROI re-locks from the drawn outline when the sample outgrows the last outline; over-range pixels keep the outline

## 0.4.67 — 2026-11-12
### Added
- User profile photos and a "who's at the bench?" startup screen
- Setup: Collections card lists every collection with its users and folders, with record-here, rename and new

## 0.4.66 — 2026-11-12
### Added
- New collection from the user menu; rename a collection

## 0.4.65 — 2026-11-12
### Changed
- The user list is stored on the SSD and travels with it

## 0.4.64 — 2026-11-12
### Added
- User profiles with shared collections and a per-user project profile

## 0.4.63 — 2026-11-11
### Added
- Collections: per-user/project folders for runs; record and arm into the selected collection (picker locked while live); top-bar indicator and "Recording to" label
- Move runs between collections; drive moves keep the collection and refuse name clashes
- Drive index keeps every collection; offline cards per collection
- Per-volume migration into collections with dry run, confirmation, log and index rewrite
### Fixed
- Windows installer no longer fails on the PySpin probe under PowerShell 5.1, and installs the Spinnaker SDK even when PySpin already imports
### Internal
- Single "busy" check covering recording, arm, control and jobs; jobs and locks keyed by run.

## 0.4.62 — 2026-10-27
### Fixed
- Wrapped (over-range) pixels are flagged even when nothing else in the frame is hot

## 0.4.61 — 2026-10-27
### Added
- Smart ROI keeps bounded mean/min readouts while pixels are over range; over-range counts stored per frame and in overlays

## 0.4.60 — 2026-10-27
### Added
- Plain-language camera connect errors: Spinnaker -1023/-1024 explained, with the fix command and the raw error shown
- Visible video: exposure, brightness and contrast sliders for live and recorded video, remembered per run and applied to exported clips
- Optional visible sample analysis on the adjusted video
- Presets: save visible, camera and display settings as named presets and apply them
- Smart ROI rail row with expandable table and per-ring show/hide
### Fixed
- Camera full-range visible video shown as full range; unknown range never shown as healthy
- Smart ROI: stale outlines, readouts and export columns are muted or blanked instead of shown as current; rings capped at 100 px; compute failures reported as errors
- Playback: stored ROIs never overwritten before run info loads; frames never stuck loading after a recompute
### Internal
- Captured real-run fixtures and acceptance tests for smart ROI; redacted MAC/IPv6 addresses in captured network fixtures.

## 0.4.59 — 2026-10-21
### Added
- Smart ROI: tracked contour ROI with offset rings, live feed, playback series, export columns and drawing tool
- Region masks: draw include/exclude regions for the colour range and frame stats, stored with recordings and editable per run
- "Remove RF banding" switch: display filter for 13.56 MHz banding on the image, snapshots and media export, applied only above camera noise
- Post-run visible sample analysis: sample area, brightening and flash events, timeline plot, flashes shown as playback marks
### Fixed
- Playback mark stepping moves by frame so wall-clock marks never trap the buttons
- Visible analysis reports missing or empty segments and times out a stuck ffmpeg decode

## 0.4.58 — 2026-10-13
### Fixed
- A rectangle ROI no longer crashes the live temperature feed

## 0.4.57 — 2026-10-13
### Changed
- Camera outage logs one traceback, then one line per retry

## 0.4.56 — 2026-10-09
### Added
- Bulk rename of selected runs

## 0.4.55 — 2026-10-08
### Changed
- Exported files are named after the run's display name

## 0.4.54 — 2026-10-08
### Added
- Rename a run (display name) and add notes after recording
- Per-ROI heating rate and threshold alarm in live view
- Undo/redo ROI edits (Cmd/Ctrl+Z, Cmd/Ctrl+Y); reach stacked ROIs with number keys and Alt-click
- Time plot: distinct dashed RF/CXN lines, in-plot key, live RF power and setpoint (PR #2, #7)
### Fixed
- Acquisition: deeper driver buffer queue, packet resend, frame-gap attribution, 16-bit frame_id wrap handled
- Recording detects camera stream stalls and never reports a stalled run as complete
- Stop returns in seconds; post-stop exports run in the background
- Visible video aligned to the thermal clock using each segment's first-frame arrival; torn first frame hidden
- Alignment picks recorded in image coordinates when the display is flipped; per-ROI distance and reflected temperature persist
### Changed
- Moving an ROI in playback is faster (only ROI pixels converted; frames cached)

## 0.4.53 — 2026-09-24
### Added
- Playback plots the AIT tune/load capacitor positions on the right axis

## 0.4.52 — 2026-09-24
### Added
- AIT tune/load capacitor positions recorded with each control sample

## 0.4.51 — 2026-09-24
### Internal
- Strict mypy errors cleared for the backend CI job.

## 0.4.50 — 2026-09-24
### Changed
- Runs on an unplugged drive stay listed as offline; full-verify toggle removed

## 0.4.49 — 2026-09-24
### Fixed
- The macOS Recovery volume is no longer offered as an offload drive
### Internal
- Drive offload moved onto the shared lab-storage library.

## 0.4.48 — 2026-09-23
### Fixed
- Visible RTSP recorder reconnects into new segments after a mid-run stream loss

## 0.4.47 — 2026-09-23
### Changed
- Auto-connect keeps retrying while no camera is connected

## 0.4.46 — 2026-09-23
### Fixed
- Subnet fix command names the real macOS network service

## 0.4.45 — 2026-09-15
### Added
- Acquisition auto-reconnect watchdog, stall detection, connect retry and auto-connect at startup

## 0.4.44 — 2026-09-15
### Added
- Warning when no host network interface is on the configured camera's subnet

## 0.4.43 — 2026-09-15
### Fixed
- Selection bar "done" button stays inline

## 0.4.42 — 2026-09-15
### Changed
- Prominent bulk-action bar with live progress; clearer search and verify labels

## 0.4.41 — 2026-09-15
### Added
- Experiment organization: per-run star and tags (autocomplete), filter and sort, multi-select bulk actions; labels travel with moved runs
### Internal
- gifsicle installed on Windows.

## 0.4.40 — 2026-09-15
### Changed
- GIFs compressed with gifsicle (lossy, full resolution) instead of downscaled

## 0.4.39 — 2026-09-15
### Changed
- GIF exports default to a 25 MB cap

## 0.4.38 — 2026-09-15
### Added
- Full-verify toggle for drive moves; clearer frame and series loading states

## 0.4.37 — 2026-09-15
### Fixed
- Storage header is local/drive aware; integrity check skips OS junk files across platforms

## 0.4.36 — 2026-09-15
### Fixed
- exFAT drive moves: source deleted, stale destination overwritten, `.partial` hidden

## 0.4.35 — 2026-09-15
### Fixed
- Linux systemd installer restarts the service so updates take effect

## 0.4.34 — 2026-09-15
### Fixed
- PySpin decoupled from libSpinVideo/ffmpeg so it imports on Fedora

## 0.4.33 — 2026-09-15
### Fixed
- PySpin import on Fedora (libSpinUpdate and ffmpeg soname compatibility)
### Internal
- `fri-linux-doctor.sh` for PySpin diagnostics.

## 0.4.32 — 2026-09-15
### Fixed
- Executable-stack flag cleared on Spinnaker libraries for Fedora/SELinux

## 0.4.31 — 2026-09-15
### Added
- Linux installer: PySpin on Fedora, persistent updater and uninstaller

## 0.4.30 — 2026-09-15
### Fixed
- Linux `curl | bash` installer was a silent no-op; Fedora, Arch and openSUSE supported

## 0.4.29 — 2026-09-15
### Added
- `FRI_EXPERIMENTS_ROOT` environment variable sets the experiments directory

## 0.4.28 — 2026-09-15
### Added
- Site banner when the local operator is older than the deployed site

## 0.4.27 — 2026-09-11
### Added
- Warning when arming an RF trigger with no RF generator linked

## 0.4.26 — 2026-09-09
### Added
- Setup warns when another host interface shares the camera's subnet

## 0.4.25 — 2026-09-09
### Fixed
- Service-worker cache deletion limited to this app's caches

## 0.4.24 — 2026-09-09
### Fixed
- Control telemetry no longer shown as timeline markers

## 0.4.23 — 2026-09-08
### Changed
- Recording panel redesign: Record now vs Armed trigger, simpler form, clear status

## 0.4.22 — 2026-09-08
### Fixed
- Reliable offline fallback page; stale app shell no longer cached

## 0.4.21 — 2026-09-08
### Added
- Playback plots RF power against temperature; live strip labels the manual heartbeat

## 0.4.20 — 2026-09-08
### Added
- Offline page pointing at the local operator

## 0.4.19 — 2026-09-08
### Added
- RF power frame-aligned in the run; RF UI hidden unless the generator is linked

## 0.4.18 — 2026-09-08
### Added
- RF-ON as a recording trigger in the arm panel

## 0.4.17 — 2026-09-08
### Added
- Live ROI temperature feed and control telemetry for closed-loop RF

## 0.4.16 — 2026-09-07
### Changed
- GIF export stays full resolution under a size cap using temporal denoise

## 0.4.15 — 2026-09-07
### Fixed
- Visible-camera overlay persists when the opacity slider is dismissed

## 0.4.14 — 2026-09-06
### Added
- Hover to read crowded event labels on the time plot

## 0.4.13 — 2026-09-06
### Changed
- Event labels on the time plot stacked and coloured so close events do not overlap

## 0.4.12 — 2026-09-06
### Changed
- GIF size cap uses the full budget for best resolution

## 0.4.11 — 2026-09-06
### Added
- Media export output size cap (MP4 bitrate, GIF downscale)

## 0.4.10 — 2026-09-05
### Added
- RF-link: recording triggers (mark/start/stop) from the RF tool, with settings and last received event shown
### Changed
- Spot tool drawn as a crosshair reticle

## 0.4.9 — 2026-09-05
### Changed
- Spline (polyline) ROI is a Catmull-Rom curve

## 0.4.8 — 2026-09-05
### Fixed
- Timeline shows only real events (camera_state removed)

## 0.4.7 — 2026-09-05
### Added
- Timeline event legend with a distinct NUC colour

## 0.4.6 — 2026-09-05
### Added
- Live strip: save image, ROI show/hide, visible overlay and palette

## 0.4.5 — 2026-09-05
### Fixed
- Media scrubber event ticks visible

## 0.4.4 — 2026-09-05
### Fixed
- Palette flyout width and names; flyout stays open until toggled

## 0.4.3 — 2026-09-05
### Added
- Event ticks on the media scrubber; palette strip picker
### Fixed
- Encode temporary file handling

## 0.4.2 — 2026-09-05
### Added
- Progress readout for the media-export preview range scan

## 0.4.1 — 2026-09-04
### Changed
- Readable sans-serif face for run names

## 0.4.0 — 2026-09-04
### Added
- Visible-camera overlay with opacity in media export; inline opacity slider on the overlay button
- Media export palette picker; readable multi-ROI plot and colour-bar labels
- Playback: event ticks on the scrubber, reliable spacebar
- Exported ROI labels avoid the shapes, with leader lines

## 0.3.0 — 2026-09-04
### Added
- Left-strip shortcuts: media export, save image, ROI toggle, visible overlay, regenerate
- Drag ROI labels off the image
### Changed
- Space Mono for the monospace face; flat strip glyphs with tooltips
### Fixed
- Media export timestamp toggle removes the elapsed-time label

## 0.2.0 — 2026-09-04
### Added
- App version shown in the status bar (first maintained version)

## Before 0.2.0 — 2026-09-03 to 2026-09-04
### Added
- External-drive offload: drive detection, registered drives, verified copy and move of runs, storage picker
- Media export editor: windowed MP4/GIF with title/frame-stats overlays, crop bar, live preview, multi-ROI plot strip
- Over-range (saturated/wrapped) pixels flagged in magenta and excluded from stats; robust auto colour range
- ROI label chips with collision avoidance and leader lines; multi-select, group move and vertex editing
- Interactive temperature scale bar with editable max/min and auto/lock
- Offline project-profile builder with a materials and processes library
### Changed
- Playback reads frames in blocks with prefetch; whole-run ROI series computed with stride
### Fixed
- ROIs are per experiment (no cross-run contamination); ROI overlay correct on Retina displays when flipped

## Before 0.2.0 — 2026-09-02 (milestones M6 to M11)
### Added
- ROIs: spot, rectangle, circle, ellipse, line, polyline, polygon, freehand; temperature-vs-time plots live and in playback; delta trace; per-ROI emissivity and reflected temperature
- Camera controls: object parameters, case, NUC mode, frame rate, NUC now; NUC hold during recording
- Exports: ROI series CSV, frame CSV/TIFF/PNG/NPY, HDF5, frame-range zip or TIFF stack, PDF report, thermal preview video, per-run README and ROI plot
- Event marks during recording (with hotkeys) and post-hoc metadata edits
- Visible camera: RTSP recording beside the thermal store, live MJPEG preview, side-by-side and overlay views, homography alignment calibration
- Armed recording with start/end triggers (manual, delay, threshold, frame count, duration)
- Site mode: UI served from GitHub Pages talking to the local operator
- One-command installers for macOS, Windows and Ubuntu
- Analysis tools: isotherms, hot/cold markers, line profile and histogram, reference-frame subtraction, display filters, perceptual palettes, segmentation, temporal max/min hold, display units
- Run management: delete a run, size on disk, pop-out rail windows, save image as PNG, project profile for metadata fields and mark buttons

## Before 0.2.0 — 2026-09-01 (milestones M1 to M5)
### Added
- Project skeleton with camera abstraction and simulated backend; GigE Vision discovery with subnet diagnosis
- Spinnaker camera backend verified on the A70
- Live view: acquisition service, FastAPI + WebSocket API, React UI with setup page
- Lossless scientific recording to Zarr
- Playback: experiments list, timeline and frame endpoints, Studio layout with collapsible rail and dock
- Experiment cards with preview images, hover-scrub keyframes and reveal-in-folder
