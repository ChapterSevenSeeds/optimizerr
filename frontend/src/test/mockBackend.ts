import { vi } from "vitest";
import type { LibraryInfo, MediaFileInfo, NotificationInfo, WorkerInfo } from "../api/client";

const PAGE_SIZE = 2;
export const UPDATED_AT = new Date(2026, 11, 24, 18, 30).getTime() / 1000;

/** What the fake server knows. Tests change it to set up a situation. */
export function createBackend() {
  return {
    files: {
      queued: [
        { id: 1, path: "/media/Movies/Alien.mkv", size_bytes: 9 * 1024 ** 3, error: null, updated_at: UPDATED_AT, processing_seconds: null },
        { id: 2, path: "/media/Movies/Brazil.mkv", size_bytes: 9 * 1024 ** 3, error: null, updated_at: UPDATED_AT, processing_seconds: null },
      ],
      finished: [{ id: 3, path: "/media/Movies/Casablanca.mkv", size_bytes: 9 * 1024 ** 3, error: null, updated_at: UPDATED_AT, processing_seconds: 125 }],
      errored: [{ id: 4, path: "/media/Movies/Dune.mkv", size_bytes: 9 * 1024 ** 3, error: "ffmpeg failed: broken", updated_at: UPDATED_AT, processing_seconds: 42 }],
    } as Record<string, MediaFileInfo[]>,
    workers: [
      {
        id: 1,
        name: "Basement PC",
        url: "http://192.168.1.50:8081",
        enabled: true,
        paused: false,
        online: true,
        error: null,
        encoder: "h264_nvenc",
        free_disk_bytes: 100 * 1024 ** 3,
        stats: {
          cpu: { percent: 12.3, temperature: null, memory_used_bytes: 10 * 1024 ** 3, memory_total_bytes: 32 * 1024 ** 3 },
          gpu: { percent: 45, temperature: 61, memory_used_bytes: 2 * 1024 ** 3, memory_total_bytes: 16 * 1024 ** 3 },
        },
        job: { path: "/media/Movies/Eraserhead.mkv", size_bytes: 20 * 1024 ** 3, step: "Transcoding", progress: 0.25, eta_seconds: 5400 },
      },
    ] as WorkerInfo[],
    libraries: [
      {
        id: 1,
        name: "Movies",
        path: "/media/Movies",
        available: true,
        video_count: 1234,
        folder_count: 56,
        size_bytes: 7.5 * 1024 ** 4,
      },
    ] as LibraryInfo[],
    notifications: [{ id: 1, name: "Discord", url_masked: "discord://••••", enabled: true }] as NotificationInfo[],
    settings: {
      transfer_limit_kbps: 20000,
      scan_interval_seconds: 300,
      settle_seconds: 10,
      start_workers_automatically: true,
      workers_started: true,
      output_dir: "/output",
      output_dir_available: true,
    },
    /** The open WebSocket, once the app has connected. */
    socket: null as FakeWebSocket | null,
    /** Every request that changes something, as [method, path, body]. */
    changes: [] as [string, string, unknown][],
    /** Responses for specific changes, by "METHOD /path". Others succeed with an empty body. */
    responses: {} as Record<string, { status: number; body: unknown }>,
  };
}

/** A connection the tests control. It does nothing by itself. */
class FakeWebSocket {
  onopen = () => {};
  onmessage = (_event: { data: string }) => {};
  onclose = (_event: { code: number }) => {};
  close() {}

  receive(message: unknown) {
    this.onmessage({ data: JSON.stringify(message) });
  }
}

export type Backend = ReturnType<typeof createBackend>;

export function installBackend(backend: Backend) {
  function read(url: URL): unknown {
    switch (url.pathname) {
      case "/api/files": {
        const search = url.searchParams.get("search")?.toLowerCase() ?? "";
        const files = backend.files[url.searchParams.get("status")!].filter((file) =>
          file.path.toLowerCase().includes(search),
        );
        const end = Number(url.searchParams.get("page")) * PAGE_SIZE;
        return {
          total: files.length,
          pages: Math.ceil(files.length / PAGE_SIZE),
          files: files.slice(end - PAGE_SIZE, end),
        };
      }
      case "/api/workers":
        return backend.workers;
      case "/api/libraries":
        return backend.libraries;
      case "/api/notifications":
        return backend.notifications;
      case "/api/settings":
        return backend.settings;
      default:
        throw new Error(`Unexpected request: ${url.pathname}`);
    }
  }

  vi.stubGlobal(
    "WebSocket",
    class extends FakeWebSocket {
      constructor() {
        super();
        backend.socket = this;
      }
    },
  );

  vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, "http://localhost");
    const method = init.method ?? "GET";
    if (method === "GET") {
      return Response.json(read(url));
    }
    backend.changes.push([method, url.pathname, init.body ? JSON.parse(init.body as string) : null]);
    const response = backend.responses[`${method} ${url.pathname}`] ?? { status: 200, body: {} };
    return Response.json(response.body, { status: response.status });
  });
}
