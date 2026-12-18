import { useRef, useState } from "react";
import { irFormatLabel, runSize } from "../lib/runMeta.ts";
import { api, type Experiment, type Previews } from "../lib/api.ts";
import { keyOf } from "../lib/runKey.ts";
import { formatSeconds, keyframeBackgroundPosition, keyframeIndex } from "../lib/keyframes.ts";
import { hasRois, loadRois, roisDifferFromStored } from "../lib/roi.ts";
import { displayName } from "../lib/organize.ts";
import { isOffline } from "../lib/storageSummary.ts";
import { TagPopover } from "./TagPopover.tsx";
import { MoveToCollection } from "./MoveToCollection.tsx";
import { renderProgress } from "../lib/renderProgress.ts";

interface Props {
  exp: Experiment; onOpen: () => void; onChanged: () => void;
  driveConnected?: boolean;
  universe?: string[];                              // all tags in use, for autocomplete
  selecting?: boolean;                             // selection mode on?
  selected?: boolean;                              // is this card selected?
  onToggleSelect?: (e: React.MouseEvent) => void;  // shift-aware toggle
  onFilterTag?: (tag: string) => void;             // click a chip to filter by it
  collectionTargets?: string[];                    // where "move to collection…" can send it
}

const roiStorage: Storage | null = (() => { try { return typeof localStorage !== "undefined" ? localStorage : null; } catch { return null; } })();

export function ExperimentCard({
  exp, onOpen, onChanged, driveConnected = false,
  universe = [], selecting = false, selected = false, onToggleSelect, onFilterTag, collectionTargets = [],
}: Props) {
  // Flag runs whose ROIs have been edited since their exports were built: the run has a saved
  // working set that differs from the ROIs stored (and exported) with the recording.
  const rk = keyOf(exp);
  const scope = `exp.${rk}`;
  const roisDiffer = hasRois(roiStorage, scope) && roisDifferFromStored(loadRois(roiStorage, scope).rois, exp.rois ?? null);
  const [k, setK] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [move, setMove] = useState<{ done: number; total: number } | null>(null);
  const rendering = renderProgress(exp.export);
  const wasRendering = useRef(false);  // seen rendering this session -> say when it finishes
  if (rendering) wasRendering.current = true;
  const [showTags, setShowTags] = useState(false);
  // Inline edit of the display name or notes (sidecar only; the run folder is never renamed).
  const [editing, setEditing] = useState<"title" | "notes" | null>(null);
  const [draft, setDraft] = useState("");
  const cancelled = useRef(false);
  const onDrive = exp.library === "drive";
  const tags = exp.tags ?? [];
  const lib = exp.library === "drive" ? "drive" : "local";

  // Persist star/tags to this run's sidecar (the card's own library copy). Optimistic via onChanged.
  async function saveLabels(next: { starred?: boolean; tags?: string[]; title?: string; notes?: string }) {
    try {
      await api.setLabels(rk, {
        starred: next.starred ?? !!exp.starred, tags: next.tags ?? tags, library: lib,
        ...(next.title !== undefined ? { title: next.title } : {}),
        ...(next.notes !== undefined ? { notes: next.notes } : {}),
      });
      onChanged();
    } catch (e) { setNote(String(e)); }
  }
  function startEdit(field: "title" | "notes") {
    cancelled.current = false;
    setDraft((field === "title" ? exp.title : exp.notes) ?? "");
    setEditing(field);
  }
  function commitEdit(field: "title" | "notes") {
    if (editing !== field) return;
    setEditing(null);
    if (cancelled.current) return;
    const before = (field === "title" ? exp.title : exp.notes) ?? "";
    if (draft.trim() !== before.trim()) void saveLabels({ [field]: draft });
  }
  const cancelEdit = () => { cancelled.current = true; setEditing(null); };

  // Offload to the drive (or bring back), copy → verify → delete, with a progress bar.
  async function moveTo(to: "drive" | "local") {
    setBusy(true); setNote(null); setMove({ done: 0, total: 0 });
    try {
      await api.moveExperiment(rk, to);
      for (;;) {
        await new Promise((r) => setTimeout(r, 600));
        const jb = await api.moveStatus(rk);
        setMove({ done: jb.done ?? 0, total: jb.total ?? 0 });
        if (jb.state === "done") { onChanged(); break; }
        if (jb.state === "error") { setNote(jb.error ?? "move failed"); break; }
        if (jb.state === "idle") break;
      }
    } catch (e) { setNote(String(e)); } finally { setBusy(false); setMove(null); }
  }
  // Rename into another collection of the same volume (instant; refused while the run is busy).
  async function moveToCollection(to: string) {
    setBusy(true); setNote(null);
    try { await api.moveToCollection(rk, to, onDrive ? "drive" : "local"); onChanged(); }
    catch (e) { setNote(String(e)); } finally { setBusy(false); }
  }
  // The regenerate response is authoritative the instant it comes back — don't wait on the
  // parent's refetch (onChanged) to see the new preview, in case it's slow or the parent's
  // list is stale for another reason.
  const [local, setLocal] = useState<Previews | null>(null);
  const previews = exp.previews ?? local;
  const kf = previews?.keyframes;
  const count = kf?.count ?? 0;
  const n = exp.n_frames ?? exp.frames_on_disk;
  const meta = exp.experiment ?? {};
  // content-addressed cache key: regenerated previews change the sha, so the URL changes
  const v = previews ? `${previews.preview.sha256.slice(0, 12)}` : "";
  const kv = previews ? `${previews.keyframes.sha256.slice(0, 12)}` : "";
  const dropped = (exp.manifest as { queue_dropped?: number } | null)?.queue_dropped ?? 0;

  function onMove(e: React.MouseEvent<HTMLDivElement>) {
    if (!count) return;
    const r = e.currentTarget.getBoundingClientRect();
    setK(keyframeIndex(e.clientX - r.left, r.width, count));
  }
  async function remove(e: React.MouseEvent) {
    e.stopPropagation();
    const ok = window.confirm(`Delete "${exp.name}" for good?\n\nThis removes the whole run folder (thermal.zarr, visible video, exports). There is no undo.`);
    if (!ok) return;
    setBusy(true); setNote(null);
    try { await api.deleteExperiment(rk); onChanged(); } catch (err) { setNote(String(err)); } finally { setBusy(false); }
  }
  async function reveal(e: React.MouseEvent) {
    e.stopPropagation();
    setBusy(true);
    setNote(null);
    try {
      const r = await api.reveal(rk);
      if (!r.ok) setNote(`${r.error ?? "reveal failed"} — ${r.path}`);
    } catch (err) {
      setNote(String(err));
    } finally {
      setBusy(false);
    }
  }
  async function exportH5(e: React.MouseEvent) {
    e.stopPropagation();
    setBusy(true);
    setNote(null);
    try {
      const r = await api.exportHdf5(rk);
      setNote(`HDF5 written (${(r.size_bytes / 1e6).toFixed(1)} MB): ${r.path}`);
    } catch (err) {
      setNote(String(err));
    } finally {
      setBusy(false);
    }
  }
  async function regen(e: React.MouseEvent) {
    e.stopPropagation();
    setBusy(true);
    setNote(null);
    try {
      setLocal(await api.regeneratePreviews(rk));
      onChanged();
    } catch (err) {
      setNote(String(err));
    } finally {
      setBusy(false);
    }
  }

  const unitLabel = previews?.units === "counts" ? " (raw counts)" : "";

  // Drive unplugged: a last-seen entry. Browsable (name, details, tags) but nothing that needs the
  // files is offered, and it is styled apart so it can never pass for a readable run.
  if (isOffline(exp)) {
    const label = exp.drive_label ?? "the drive";
    const seen = exp.last_seen_utc ? new Date(exp.last_seen_utc).toLocaleString() : null;
    return (
      <div className="exp-card offline" title={`Stored on ${label}, which is not connected`}>
        <div className="thumb">
          <div className="ph">on {label}<br />not connected</div>
        </div>
        <div className="body">
          <span className="name">{exp.starred ? "★ " : ""}{displayName(exp)}</span>
          {exp.title && <span className="folder-name" title="folder name on disk">{exp.name}</span>}
          {exp.notes && <div className="notes ro">{exp.notes}</div>}
          <span className="meta">
            {exp.duration_s != null && <span>{formatSeconds(exp.duration_s)}</span>}
            <span>{n} fr</span>
            {exp.size_bytes != null && <span>{runSize(exp.size_bytes)}</span>}
            {meta.material != null && <span>{String(meta.material)}</span>}
          </span>
          <span><span className="badge offline">Offline · {label}</span></span>
          {tags.length > 0 && (
            <div className="tag-row">
              {tags.map((t) => (
                <button key={t} className="tag-chip" title={`filter by ${t}`} onClick={() => onFilterTag?.(t)}>{t}</button>
              ))}
            </div>
          )}
          <div className="hint">Plug in {label} to open, move or delete this run.{seen ? ` Last seen ${seen}.` : ""}</div>
        </div>
      </div>
    );
  }
  return (
    <div className={`exp-card${selected ? " selected" : ""}`}>
      <div className="thumb" onMouseMove={onMove} onMouseLeave={() => setK(null)}
        onClick={selecting ? onToggleSelect : onOpen} title={selecting ? "select" : "open"}>
        {selecting && (
          <input type="checkbox" className="card-check" checked={selected} readOnly
            aria-label={`select ${exp.name}`} />
        )}
        <button className={`star${exp.starred ? " on" : ""}`} title={exp.starred ? "unstar" : "star"}
          aria-label={exp.starred ? "unstar" : "star"}
          onClick={(e) => { e.stopPropagation(); saveLabels({ starred: !exp.starred }); }}>★</button>
        {previews ? (
          <>
            <img src={`${api.previewUrl(rk)}&v=${v}`} alt="" />
            {k !== null && kf && (
              <div
                className="kf"
                style={{
                  backgroundImage: `url(${api.keyframesUrl(rk)}&v=${kv})`,
                  backgroundPosition: keyframeBackgroundPosition(k, count),
                  backgroundSize: `${count * 100}% 100%`,
                }}
              />
            )}
            <span className="t">
              {k !== null && kf ? `t = ${formatSeconds(kf.t_s[k] ?? 0)}${unitLabel}` : `${n} frames · ${exp.duration_s != null ? formatSeconds(exp.duration_s) : "—"}`}
            </span>
          </>
        ) : (
          <div className="ph">
            no preview
            {n ? (
              <button className="secondary" style={{ marginLeft: 8 }} disabled={busy} onClick={regen}>
                generate
              </button>
            ) : null}
          </div>
        )}
      </div>
      <div className="body">
        {editing === "title" ? (
          <input className="name-edit" autoFocus value={draft} maxLength={120} placeholder={exp.name}
            aria-label="display name" title="Display name (Enter to save, Esc to cancel, empty = folder name)"
            onChange={(e) => setDraft(e.target.value)} onBlur={() => commitEdit("title")}
            onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); if (e.key === "Escape") cancelEdit(); }} />
        ) : (
          <span className="name-row">
            <span className="name" title={exp.name}>{displayName(exp)}</span>
            <button className="icon-btn" aria-label="rename" title="Rename — changes the name shown here; the folder on disk keeps its name"
              onClick={() => startEdit("title")}>✎</button>
          </span>
        )}
        {exp.title && editing !== "title" && <span className="folder-name" title="folder name on disk">{exp.name}</span>}
        {editing === "notes" ? (
          <div className="notes-edit">
            <textarea autoFocus rows={4} value={draft} maxLength={10000} aria-label="notes"
              placeholder="what was this run? sample, settings, what happened…"
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape") cancelEdit(); if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) commitEdit("notes"); }} />
            <div className="actions-row">
              <button className="primary" onClick={() => commitEdit("notes")} title="Save notes (⌘/Ctrl+Enter)">save notes</button>
              <button className="secondary" onClick={cancelEdit}>cancel</button>
            </div>
          </div>
        ) : exp.notes ? (
          <div className="notes" title="click to edit notes" onClick={() => startEdit("notes")}>{exp.notes}</div>
        ) : null}
        <span className="meta">
          {exp.duration_s != null && <span>{formatSeconds(exp.duration_s)}</span>}
          <span>{n} fr</span>
          {exp.size_bytes != null && <span title="size on disk (all files in the run folder)">{runSize(exp.size_bytes)}</span>}
          {exp.ir_format && <span title={exp.ir_format}>{irFormatLabel(exp.ir_format)}</span>}
          {meta.material != null && <span>{String(meta.material)}</span>}
          {meta.rf_forward_power_w != null && <span>{String(meta.rf_forward_power_w)} W</span>}
        </span>
        <span>
          {exp.complete ? <span className="badge ok">complete</span> : <span className="badge bad">INCOMPLETE{dropped ? ` · ${dropped} dropped` : ""}</span>}
          <span className="badge lib" style={{ marginLeft: 6 }} title={onDrive ? "Stored on the external drive" : "Stored on local disk"}>{onDrive ? "Drive" : "Local"}</span>
          {roisDiffer && <span className="badge warn" style={{ marginLeft: 6 }} title="You've changed this run's ROIs since its exports were built. Open it and regenerate to update the ROI plot, video and roi_series.csv.">ROIs edited</span>}
        </span>
        <div className="tag-row">
          {tags.map((t) => (
            <button key={t} className="tag-chip" title={`filter by ${t}`} onClick={() => onFilterTag?.(t)}>{t}</button>
          ))}
          <span style={{ position: "relative" }}>
            <button className="tag-add" title="add tags" onClick={() => setShowTags((s) => !s)}>＋ tag</button>
            {!exp.notes && editing !== "notes" && (
              <button className="tag-add" style={{ marginLeft: 4 }} title="add notes to this run" onClick={() => startEdit("notes")}>＋ notes</button>
            )}
            {showTags && (
              <TagPopover tags={tags} universe={universe}
                onChange={(next) => saveLabels({ tags: next })} onClose={() => setShowTags(false)} />
            )}
          </span>
        </div>
        <div className="actions">
          <div className="actions-row">
            <button className="primary" disabled={!n || !!exp.error} onClick={onOpen}>
              open
            </button>
            <button className="secondary" disabled={busy} onClick={reveal} title="Show in Finder / Explorer">
              reveal
            </button>
            <button className="secondary" disabled={busy || !n || !!exp.error} onClick={exportH5} title="Export the whole recording to HDF5 (in the experiment's exports folder)">
              export
            </button>
          </div>
          <div className="actions-row">
            {onDrive ? (
              <button className="secondary" disabled={busy} onClick={() => moveTo("local")} title="Copy this run back to local disk (verified, then removed from the drive)">
                ← local disk
              </button>
            ) : (
              <button className="secondary" disabled={busy || !driveConnected} onClick={() => moveTo("drive")}
                title={driveConnected ? "Move this run to the external drive to free local space (copy → verify → delete)" : "Register an external drive in Setup → Storage first"}>
                move to drive →
              </button>
            )}
            <button className="danger-quiet" disabled={busy} onClick={remove} title="Delete this run and everything in its folder (no undo)">
              delete
            </button>
          </div>
          {collectionTargets.length > 0 && (
            <div className="actions-row">
              <MoveToCollection targets={collectionTargets} disabled={busy} onPick={moveToCollection} />
            </div>
          )}
        </div>
        {rendering ? (
          <div style={{ marginTop: 4 }} title="A move started now waits until this finishes">
            <div className="hint">{rendering.label}{rendering.eta ? ` · ${rendering.eta}` : ""}</div>
            <div className="progressbar" style={{ marginTop: 3 }}><div className={`progressbar-fill${rendering.pct === null ? " indeterminate" : ""}`} style={rendering.pct === null ? undefined : { width: `${rendering.pct}%` }} /></div>
          </div>
        ) : wasRendering.current && !move && (
          <div className="hint" style={{ marginTop: 4 }}>done rendering: ready to move</div>
        )}
        {move && (
          <div style={{ marginTop: 4 }}>
            <div className="hint">{onDrive ? "bringing back to local" : "moving to drive"}… {move.total > 0 ? `${Math.round((move.done / move.total) * 100)}%` : ""}</div>
            <div className="progressbar" style={{ marginTop: 3 }}><div className={`progressbar-fill${move.total > 0 ? "" : " indeterminate"}`} style={move.total > 0 ? { width: `${Math.min(100, Math.round((move.done / move.total) * 100))}%` } : undefined} /></div>
          </div>
        )}
        {exp.error && <div className="errbox">{exp.error}</div>}
        {note && <div className={note.startsWith("HDF5 written") ? "hint" : "errbox"} style={{ wordBreak: "break-all" }}>{note}</div>}
      </div>
    </div>
  );
}
