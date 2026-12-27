import type { ProgressContract } from "./api/client";

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) {
    return "—";
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  for (const unit of units) {
    value /= 1024;
    if (value < 1024 || unit === "TiB") {
      return `${value.toFixed(1)} ${unit}`;
    }
  }
  return `${bytes} B`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "—";
  }
  const rounded = Math.max(0, Math.round(seconds));
  if (rounded < 60) {
    return `${rounded}s`;
  }
  const minutes = Math.floor(rounded / 60);
  const remainingSeconds = rounded % 60;
  if (minutes < 60) {
    return `${minutes}m ${remainingSeconds}s`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

export function formatProgress(progress: ProgressContract | null | undefined): string {
  if (progress === null || progress === undefined) {
    return "Waiting for progress…";
  }
  const amounts =
    progress.unit === "bytes"
      ? `${formatBytes(progress.processed)} / ${formatBytes(progress.total)}`
      : `${formatDuration(progress.processed)} / ${formatDuration(progress.total)}`;
  if (progress.percent !== null && progress.percent !== undefined) {
    return `${amounts} (${progress.percent.toFixed(1)}%)`;
  }
  return amounts;
}

export function formatLimit(kbps: number): string {
  if (kbps <= 0) {
    return "Unlimited";
  }
  return `${kbps.toLocaleString()} KiB/s`;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString();
}
