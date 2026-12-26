import { OptimizerrApi } from "./Api";

export const api = new OptimizerrApi();

export type {
  JobContract,
  NotificationContract,
  NotificationCreate,
  NotificationUpdate,
  ProgressContract,
  SettingsContract,
  StatsResponseContract,
  WorkerContract,
  WorkerCreate,
  WorkerTestResult,
  WorkerUpdate,
} from "./Api";
