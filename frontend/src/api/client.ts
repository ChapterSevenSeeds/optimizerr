import { MutationCache, QueryClient } from "@tanstack/react-query";
import { OptimizerrApi } from "./Api";

// Without a format, error details of endpoints that return nothing are not parsed.
export const { api } = new OptimizerrApi({ baseApiParams: { format: "json" } });

export type { DeviceStats, LibraryInfo, MediaFileInfo, NotificationInfo, SettingsInfo, SettingsInput, WorkerInfo } from "./Api";

export function createQueryClient(): QueryClient {
  const queryClient: QueryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
    // Any change can affect any page, so simply reload what is on screen.
    mutationCache: new MutationCache({ onSettled: () => queryClient.invalidateQueries() }),
  });
  return queryClient;
}
