import { OptimizerrApi } from "./Api";

export const api = new OptimizerrApi();

export type {
  CopyLocalJobContract,
  CopyRemoteJobContract,
  FailedJobContract,
  FfmpegJobContract,
  FinishedJobContract,
  JobContract,
  ProgressContract,
  ProgressUnit,
  QueuedJobContract,
  StartingJobContract,
  StatsResponseContract,
} from "./Api";
