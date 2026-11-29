// Run-card labels: plain figures instead of "0 MB" and "TL 10mK".

export function runSize(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(2)} GB`;
  if (bytes > 0 && bytes < 1e6) return "<1 MB";
  return `${(bytes / 1e6).toFixed(0)} MB`;
}

export function irFormatLabel(format: string): string {
  const m = /^TemperatureLinear(\d+)mK$/.exec(format);
  if (m) return `${Number(m[1]) / 1000} °C steps`;
  return format.toLowerCase();
}
