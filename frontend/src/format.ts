export function formatBytes(bytes: number): string {
  const gib = bytes / 1024 ** 3;
  if (gib < 1) {
    return `${(bytes / 1024 ** 2).toFixed(0)} MiB`;
  }
  return gib < 1024 ? `${gib.toFixed(1)} GiB` : `${(gib / 1024).toFixed(1)} TiB`;
}

export function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) {
    return `${Math.round(seconds)}s`;
  }
  if (minutes < 60) {
    return `${minutes}m`;
  }
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function formatTime(secondsSince1970: number): string {
  return new Date(secondsSince1970 * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function folderName(path: string): string {
  return path.slice(0, -fileName(path).length - 1);
}

export function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}
