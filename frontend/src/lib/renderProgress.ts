// A run's post-stop exports (GET /api/experiments → export, see api/app.py _export_info) as a
// label, a percent and a time-left estimate for the Experiments card. null = nothing rendering.

export interface ExportProgress {
  step: string;
  done: number;
  total: number;
  index?: number;
  steps?: number;
  elapsed_s?: number;
}

function fmt(s: number): string {
  if (s < 60) return `${Math.max(1, Math.round(s))} s`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function renderProgress(x: ExportProgress | null | undefined): { label: string; pct: number | null; eta: string | null } | null {
  if (!x) return null;
  const counted = x.total > 0;
  const pct = counted ? Math.min(100, Math.round((100 * x.done) / x.total)) : null;
  const what = /video/i.test(x.step) ? `rendering ${x.step}` : x.step;
  const of = x.index && x.steps ? `step ${x.index} of ${x.steps}: ` : "";
  // shortcut: the estimate is for the current step only; the video is the last and slowest step
  const eta = counted && x.done > 0 && (x.elapsed_s ?? 0) > 0
    ? `about ${fmt(((x.elapsed_s as number) * (x.total - x.done)) / x.done)} left` : null;
  return { label: `${of}${what}${pct === null ? "" : `, ${pct}%`}`, pct, eta };
}
