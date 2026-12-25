import { OptimizerrApi } from "./Api";

export const api = new OptimizerrApi();

export type {
  CurrentJobContract,
  ProgressContract,
  QueueItemContract,
  StatsResponseContract,
} from "./Api";
