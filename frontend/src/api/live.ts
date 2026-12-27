import { useEffect } from "react";
import { defineChannel } from "@chanx-js/client";
import { useChannel } from "@chanx-js/client/react";
import { useQueryClient } from "@tanstack/react-query";

/** Matches `ChangedMessage` in the server's `live.py`. Every topic is also a query key. */
interface ChangedMessage {
  action: "changed";
  payload: ("files" | "libraries" | "settings" | "workers")[];
}

const liveChannel = defineChannel<never, ChangedMessage>()({ name: "live", address: "/api/live" });

/** Loads data again when the server says it changed. Returns the state of the connection. */
export function useLiveUpdates() {
  const queryClient = useQueryClient();
  const { status } = useChannel(liveChannel, {
    buffer: "none",
    reconnectAttempts: Infinity,
    reconnectInterval: 2000,
    on: {
      changed: ({ payload }) => {
        for (const topic of payload) {
          void queryClient.invalidateQueries({ queryKey: [topic] });
        }
      },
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
