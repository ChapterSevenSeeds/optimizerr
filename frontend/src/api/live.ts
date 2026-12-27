import { useEffect } from "react";
import { defineChannel } from "@chanx-js/client";
import { useChannel } from "@chanx-js/client/react";
import { useQueryClient } from "@tanstack/react-query";
import type { LibraryInfo, SettingsInfo, WorkerInfo } from "./client";

/** Matches the messages in the server's `api/live.py`. */
type LiveMessage =
  | { action: "workers"; payload: WorkerInfo[] }
  | { action: "libraries"; payload: LibraryInfo[] }
  | { action: "settings"; payload: SettingsInfo }
  | { action: "files_changed"; payload: null };

const liveChannel = defineChannel<never, LiveMessage>()({ name: "live", address: "/api/live" });

/** Keeps the query data up to date. Returns the state of the connection. */
export function useLiveUpdates() {
  const queryClient = useQueryClient();

  async function store({ action, payload }: LiveMessage) {
    // A request that is still running could overwrite this with older data.
    await queryClient.cancelQueries({ queryKey: [action] });
    queryClient.setQueryData([action], payload);
  }

  const { status } = useChannel(liveChannel, {
    buffer: "none",
    reconnectAttempts: Infinity,
    reconnectInterval: 2000,
    on: {
      workers: store,
      libraries: store,
      settings: store,
      files_changed: () => void queryClient.invalidateQueries({ queryKey: ["files"] }),
    },
  });

  // Anything may have changed while there was no connection.
  useEffect(() => {
    if (status === "open") {
      void queryClient.invalidateQueries();
    }
  }, [status, queryClient]);

  return status;
}
