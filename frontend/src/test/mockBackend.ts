import { vi } from "vitest";
import type {
  JobContract,
  LibraryContract,
  NotificationContract,
  NotificationTestResult,
  OutputDirectoryContract,
  StatsResponseContract,
  WorkerContract,
  WorkerTestResult,
} from "../api/client";

export interface MockState {
  jobs: JobContract[];
  workers: WorkerContract[];
  notifications: NotificationContract[];
  libraries: LibraryContract[];
  output_directory: OutputDirectoryContract;
  worker_test_result: WorkerTestResult;
  notification_test_result: NotificationTestResult;
  transfer_limit_kbps: number;
  nextId: number;
  total_finished_jobs?: number;
  total_queued_jobs?: number;
  total_errored_jobs?: number;
  calls: Array<{ method: string; path: string; body: unknown }>;
}

export function createMockState(): MockState {
  return {
    transfer_limit_kbps: 20000,
    nextId: 100,
    jobs: [
      {
        id: 1,
        source_path: "/media/Action/Transcode Me.mkv",
        display_name: "Transcode Me.mkv",
        output_path: "/out/Movies/Action/Transcode Me - 1080p.mp4",
        state: "transcoding",
        progress: { unit: "seconds", processed: 30, total: 120, percent: 25, eta_seconds: 90 },
        worker_id: 1,
        worker_name: "Basement PC",
        processing_tries: 1,
        error_string: null,
        next_retry_at: null,
      },
      {
        id: 2,
        source_path: "/media/Action/Queued Movie.mkv",
        display_name: "Queued Movie.mkv",
        output_path: "/out/Movies/Action/Queued Movie - 1080p.mp4",
        state: "queued",
        progress: null,
        worker_id: null,
        worker_name: null,
        processing_tries: 0,
        error_string: null,
        next_retry_at: null,
      },
      {
        id: 3,
        source_path: "/media/Action/Done Movie.mkv",
        display_name: "Done Movie.mkv",
        output_path: "/out/Movies/Action/Done Movie - 1080p.mp4",
        state: "finished",
        progress: null,
        worker_id: 1,
        worker_name: "Basement PC",
        processing_tries: 1,
        error_string: null,
        next_retry_at: null,
      },
      {
        id: 4,
        source_path: "/media/Action/Broken Movie.mkv",
        display_name: "Broken Movie.mkv",
        output_path: "/out/Movies/Action/Broken Movie - 1080p.mp4",
        state: "failed",
        progress: null,
        worker_id: 1,
        worker_name: "Basement PC",
        processing_tries: 3,
        error_string: "ffmpeg failed: exit status 1",
        next_retry_at: null,
      },
    ],
    workers: [
      {
        id: 1,
        name: "Basement PC",
        url: "http://192.168.1.50:8081",
        enabled: true,
        online: true,
        api_key_set: true,
        last_seen_at: "2026-01-01T12:00:00+00:00",
        version: "2.0.0",
        free_disk_bytes: 1024 * 1024 * 1024,
        current_job_id: 1,
        protocol_ok: true,
        last_error: null,
      },
    ],
    notifications: [
      {
        id: 1,
        name: "Existing alerts",
        url_masked: "json://••••••••",
        url_set: true,
        enabled: true,
      },
    ],
    libraries: [{ id: 1, name: "Movies", path: "/media/Movies", available: true }],
    output_directory: { path: "/out", configured: true, available: true },
    worker_test_result: {
      ok: true,
      message: "Mock worker responded",
      version: "2.0.0",
      free_disk_bytes: 0,
    },
    notification_test_result: { ok: true, message: "Mock notification sent" },
    calls: [],
  };
}

function jsonResponse(status: number, body?: unknown): Response {
  if (status === 204 || body === undefined) {
    return new Response(null, { status });
  }
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function maskUrl(url: string): string {
  const scheme = url.split("://")[0];
  return scheme ? `${scheme}://••••••••` : "••••••••";
}

export function installMockBackend(state: MockState) {
  const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(rawUrl, "http://localhost");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" && init.body.length > 0 ? JSON.parse(init.body) : undefined;
    state.calls.push({ method, path: url.pathname, body });

    if (url.pathname === "/api/stats" && method === "GET") {
      const stats: StatsResponseContract = {
        generated_at: new Date().toISOString(),
        transfer_limit_kbps: state.transfer_limit_kbps,
        jobs: state.jobs,
        total_finished_jobs:
          state.total_finished_jobs ??
          state.jobs.filter((job) => job.state === "finished").length,
        total_queued_jobs:
          state.total_queued_jobs ??
          state.jobs.filter((job) => job.state === "queued" || job.state === "pending").length,
        total_errored_jobs:
          state.total_errored_jobs ??
          state.jobs.filter((job) => job.state === "failed" || job.state === "blocked").length,
        workers: state.workers,
      };
      return jsonResponse(200, stats);
    }
    if (url.pathname === "/api/settings" && method === "GET") {
      return jsonResponse(200, { transfer_limit_kbps: state.transfer_limit_kbps });
    }
    if (url.pathname === "/api/settings" && method === "PUT") {
      state.transfer_limit_kbps = body.transfer_limit_kbps;
      return jsonResponse(200, { transfer_limit_kbps: state.transfer_limit_kbps });
    }
    if (url.pathname === "/api/workers" && method === "GET") {
      return jsonResponse(200, state.workers);
    }
    if (url.pathname === "/api/workers" && method === "POST") {
      if (!body.url.startsWith("http://") && !body.url.startsWith("https://")) {
        return jsonResponse(422, { detail: "Worker URL must start with http:// or https://" });
      }
      const worker: WorkerContract = {
        id: state.nextId++,
        name: body.name,
        url: body.url.replace(/\/$/, ""),
        enabled: body.enabled,
        online: false,
        api_key_set: Boolean(body.api_key),
        last_seen_at: null,
        version: null,
        free_disk_bytes: null,
        current_job_id: null,
        protocol_ok: null,
        last_error: null,
      };
      state.workers.push(worker);
      return jsonResponse(201, worker);
    }
    const workerMatch = url.pathname.match(/^\/api\/workers\/(\d+)(\/test)?$/);
    if (workerMatch) {
      const worker = state.workers.find((candidate) => candidate.id === Number(workerMatch[1]));
      if (!worker) return jsonResponse(404, { detail: "Worker not found" });
      if (workerMatch[2] && method === "POST") {
        return jsonResponse(200, state.worker_test_result);
      }
      if (method === "PATCH") {
        if (body.name !== undefined) worker.name = body.name;
        if (body.url !== undefined) worker.url = body.url;
        if (body.enabled !== undefined) worker.enabled = body.enabled;
        if (body.api_key) worker.api_key_set = true;
        return jsonResponse(200, worker);
      }
      if (method === "DELETE") {
        state.workers = state.workers.filter((candidate) => candidate.id !== worker.id);
        return jsonResponse(204);
      }
    }
    if (url.pathname === "/api/libraries" && method === "GET") {
      return jsonResponse(200, state.libraries);
    }
    if (url.pathname === "/api/libraries" && method === "POST") {
      const path = String(body.path ?? "").trim();
      if (!path.startsWith("/")) {
        return jsonResponse(422, { detail: "Library path must be an absolute path" });
      }
      const name = String(body.name ?? "").trim() || path.split("/").filter(Boolean).pop() || "";
      if (state.libraries.some((library) => library.name.toLowerCase() === name.toLowerCase())) {
        return jsonResponse(422, { detail: `A library named '${name}' already exists` });
      }
      const library: LibraryContract = { id: state.nextId++, name, path, available: true };
      state.libraries.push(library);
      return jsonResponse(201, library);
    }
    const libraryMatch = url.pathname.match(/^\/api\/libraries\/(\d+)$/);
    if (libraryMatch && method === "DELETE") {
      const id = Number(libraryMatch[1]);
      const existing = state.libraries.find((library) => library.id === id);
      if (!existing) return jsonResponse(404, { detail: "Library not found" });
      state.libraries = state.libraries.filter((library) => library.id !== id);
      return jsonResponse(204);
    }
    if (url.pathname === "/api/output-directory" && method === "GET") {
      return jsonResponse(200, state.output_directory);
    }
    if (url.pathname === "/api/output-directory" && method === "PUT") {
      const path = String(body.path ?? "").trim();
      if (!path.startsWith("/")) {
        return jsonResponse(422, { detail: "Output directory must be an absolute path" });
      }
      state.output_directory = { path, configured: true, available: true };
      return jsonResponse(200, state.output_directory);
    }
    if (url.pathname === "/api/notifications" && method === "GET") {
      return jsonResponse(200, state.notifications);
    }
    if (url.pathname === "/api/notifications" && method === "POST") {
      if (!String(body.url).includes("://")) {
        return jsonResponse(422, { detail: "Invalid Apprise notification URL" });
      }
      const target: NotificationContract = {
        id: state.nextId++,
        name: body.name,
        url_masked: maskUrl(body.url),
        url_set: true,
        enabled: body.enabled,
      };
      state.notifications.push(target);
      return jsonResponse(201, target);
    }
    const notificationMatch = url.pathname.match(/^\/api\/notifications\/(\d+)(\/test)?$/);
    if (notificationMatch) {
      const target = state.notifications.find((candidate) => candidate.id === Number(notificationMatch[1]));
      if (!target) return jsonResponse(404, { detail: "Notification target not found" });
      if (notificationMatch[2] && method === "POST") {
        return jsonResponse(200, state.notification_test_result);
      }
      if (method === "PATCH") {
        if (body.name !== undefined) target.name = body.name;
        if (body.enabled !== undefined) target.enabled = body.enabled;
        if (body.url) {
          target.url_masked = maskUrl(body.url);
          target.url_set = true;
        }
        return jsonResponse(200, target);
      }
      if (method === "DELETE") {
        state.notifications = state.notifications.filter((candidate) => candidate.id !== target.id);
        return jsonResponse(204);
      }
    }
    const retryMatch = url.pathname.match(/^\/api\/jobs\/(\d+)\/retry$/);
    if (retryMatch && method === "POST") {
      const job = state.jobs.find((candidate) => candidate.id === Number(retryMatch[1]));
      if (!job) return jsonResponse(404, { detail: "Job not found" });
      if (job.state !== "failed") return jsonResponse(409, { detail: "Job is not in a failed state" });
      job.state = "queued";
      job.processing_tries = 0;
      job.error_string = null;
      return jsonResponse(200, { message: "Job queued for retry" });
    }
    return jsonResponse(404, { detail: `No mock route for ${method} ${url.pathname}` });
  });
  vi.stubGlobal("fetch", mockFetch);
  return mockFetch;
}
