import { OptimizerrApi } from "./Api";

export const api = new OptimizerrApi();

export type {
  JobContract,
  LibraryContract,
  NotificationContract,
  NotificationCreate,
  NotificationTestResult,
  NotificationUpdate,
  OutputDirectoryContract,
  ProgressContract,
  SettingsContract,
  StatsResponseContract,
  WorkerContract,
  WorkerCreate,
  WorkerTestResult,
  WorkerUpdate,
} from "./Api";
