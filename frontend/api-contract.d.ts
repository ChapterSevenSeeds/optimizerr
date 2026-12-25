export type JobState = "rsync_local" | "ffmpeg" | "rsync_remote";

export type ProgressUnit = "bytes" | "seconds";

export interface QueueItem {
  source_path: string;
  display_name: string;
  size_bytes: number;
}

export interface Progress {
  unit: ProgressUnit;
  processed: number;
  total: number;
  percent: number | null;
  eta_seconds: number | null;
}

export interface CurrentJob {
  source_path: string;
  display_name: string;
  size_bytes: number;
  state: JobState;
  progress: Progress | null;
}

export interface StatsResponse {
  generated_at: string;
  queue: QueueItem[];
  current: CurrentJob | null;
}
