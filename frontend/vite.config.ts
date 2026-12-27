import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

interface MockState {
  stats: Record<string, unknown> & {
    jobs: Array<Record<string, unknown>>;
    workers: Array<Record<string, unknown>>;
    transfer_limit_kbps: number;
  };
  notifications: Array<Record<string, unknown>>;
  libraries: Array<Record<string, unknown>>;
  output_directory: Record<string, unknown>;
  nextId: number;
}

function mockApi(): Plugin {
  const state: MockState = {
    stats: JSON.parse(readFileSync(fileURLToPath(new URL("./mock-stats.json", import.meta.url)), "utf8")),
    notifications: [
      {
        id: 1,
        name: "Example alerts",
        url_masked: "json://••••••••",
        url_set: true,
        enabled: true,
      },
    ],
    libraries: [{ id: 1, name: "Movies", path: "/media/Movies", available: true }],
    output_directory: { path: "/out", configured: true, available: true },
    nextId: 100,
  };

  return {
    name: "optimizerr-mock-api",
    configureServer(server) {
      server.middlewares.use("/api", (request, response, next) => {
        const method = request.method ?? "GET";
        const url = new URL(request.url ?? "/", "http://localhost");
        const path = url.pathname;

        const send = (status: number, body?: unknown) => {
          response.statusCode = status;
          if (body === undefined) {
            response.end();
            return;
          }
          response.setHeader("Content-Type", "application/json; charset=utf-8");
          response.setHeader("Cache-Control", "no-store");
          response.end(JSON.stringify(body));
        };

        const readBody = () =>
          new Promise<Record<string, unknown>>((resolve) => {
            let raw = "";
            request.on("data", (chunk) => {
              raw += chunk;
            });
            request.on("end", () => {
              try {
                resolve(raw ? (JSON.parse(raw) as Record<string, unknown>) : {});
              } catch {
                resolve({});
              }
            });
          });

        const handle = async () => {
          if (path === "/stats" && method === "GET") {
            state.stats.generated_at = new Date().toISOString();
            send(200, state.stats);
            return true;
          }
          if (path === "/settings" && method === "GET") {
            send(200, { transfer_limit_kbps: state.stats.transfer_limit_kbps });
            return true;
          }
          if (path === "/settings" && method === "PUT") {
            const body = await readBody();
            state.stats.transfer_limit_kbps = Number(body.transfer_limit_kbps ?? 0);
            send(200, { transfer_limit_kbps: state.stats.transfer_limit_kbps });
            return true;
          }
          if (path === "/workers" && method === "GET") {
            send(200, state.stats.workers);
            return true;
          }
          if (path === "/workers" && method === "POST") {
            const body = await readBody();
            const worker = {
              id: state.nextId++,
              name: body.name,
              url: String(body.url ?? "").replace(/\/$/, ""),
              enabled: body.enabled ?? true,
              online: false,
              api_key_set: Boolean(body.api_key),
              last_seen_at: null,
              version: null,
              free_disk_bytes: null,
              current_job_id: null,
              protocol_ok: null,
              last_error: null,
            };
            state.stats.workers.push(worker);
            send(201, worker);
            return true;
          }
          const workerMatch = path.match(/^\/workers\/(\d+)(\/test)?$/);
          if (workerMatch) {
            const id = Number(workerMatch[1]);
            const worker = state.stats.workers.find((candidate) => candidate.id === id);
            if (!worker) {
              send(404, { detail: "Worker not found" });
              return true;
            }
            if (workerMatch[2] && method === "POST") {
              send(200, { ok: true, message: "Mock worker responded", version: "2.0.0", free_disk_bytes: 0 });
              return true;
            }
            if (method === "PATCH") {
              const body = await readBody();
              Object.assign(worker, body);
              if (body.api_key) {
                worker.api_key_set = true;
              }
              delete worker.api_key;
              send(200, worker);
              return true;
            }
            if (method === "DELETE") {
              state.stats.workers = state.stats.workers.filter((candidate) => candidate.id !== id);
              send(204);
              return true;
            }
          }
          if (path === "/libraries" && method === "GET") {
            send(200, state.libraries);
            return true;
          }
          if (path === "/libraries" && method === "POST") {
            const body = await readBody();
            const libraryPath = String(body.path ?? "").trim();
            if (!libraryPath.startsWith("/")) {
              send(422, { detail: "Library path must be an absolute path" });
              return true;
            }
            const name =
              String(body.name ?? "").trim() ||
              libraryPath.split("/").filter(Boolean).pop() ||
              "";
            if (
              state.libraries.some(
                (library) => String(library.name).toLowerCase() === name.toLowerCase(),
              )
            ) {
              send(422, { detail: `A library named '${name}' already exists` });
              return true;
            }
            const library = { id: state.nextId++, name, path: libraryPath, available: true };
            state.libraries.push(library);
            send(201, library);
            return true;
          }
          const libraryMatch = path.match(/^\/libraries\/(\d+)$/);
          if (libraryMatch && method === "DELETE") {
            const id = Number(libraryMatch[1]);
            const existing = state.libraries.find((library) => library.id === id);
            if (!existing) {
              send(404, { detail: "Library not found" });
              return true;
            }
            state.libraries = state.libraries.filter((library) => library.id !== id);
            send(204);
            return true;
          }
          if (path === "/output-directory" && method === "GET") {
            send(200, state.output_directory);
            return true;
          }
          if (path === "/output-directory" && method === "PUT") {
            const body = await readBody();
            const outputPath = String(body.path ?? "").trim();
            if (!outputPath.startsWith("/")) {
              send(422, { detail: "Output directory must be an absolute path" });
              return true;
            }
            state.output_directory = { path: outputPath, configured: true, available: true };
            send(200, state.output_directory);
            return true;
          }
          if (path === "/notifications" && method === "GET") {
            send(200, state.notifications);
            return true;
          }
          if (path === "/notifications" && method === "POST") {
            const body = await readBody();
            const scheme = String(body.url ?? "").split("://")[0];
            const target = {
              id: state.nextId++,
              name: body.name,
              url_masked: scheme ? `${scheme}://••••••••` : "••••••••",
              url_set: true,
              enabled: body.enabled ?? true,
            };
            state.notifications.push(target);
            send(201, target);
            return true;
          }
          const notificationMatch = path.match(/^\/notifications\/(\d+)(\/test)?$/);
          if (notificationMatch) {
            const id = Number(notificationMatch[1]);
            const target = state.notifications.find((candidate) => candidate.id === id);
            if (!target) {
              send(404, { detail: "Notification target not found" });
              return true;
            }
            if (notificationMatch[2] && method === "POST") {
              send(200, { ok: true, message: "Mock notification sent" });
              return true;
            }
            if (method === "PATCH") {
              const body = await readBody();
              if (body.name !== undefined) target.name = body.name;
              if (body.enabled !== undefined) target.enabled = body.enabled;
              if (body.url) {
                const scheme = String(body.url).split("://")[0];
                target.url_masked = scheme ? `${scheme}://••••••••` : "••••••••";
                target.url_set = true;
              }
              send(200, target);
              return true;
            }
            if (method === "DELETE") {
              state.notifications = state.notifications.filter((candidate) => candidate.id !== id);
              send(204);
              return true;
            }
          }
          const retryMatch = path.match(/^\/jobs\/(\d+)\/retry$/);
          if (retryMatch && method === "POST") {
            const id = Number(retryMatch[1]);
            const job = state.stats.jobs.find((candidate) => candidate.id === id);
            if (!job) {
              send(404, { detail: "Job not found" });
              return true;
            }
            job.state = "queued";
            job.processing_tries = 0;
            job.error_string = null;
            job.next_retry_at = null;
            send(200, { message: "Job queued for retry" });
            return true;
          }
          return false;
        };

        void handle()
          .then((handled) => {
            if (!handled) next();
          })
          .catch((error) => {
            send(500, { detail: String(error) });
          });
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), mockApi()],
  server: {
    port: 5173,
  },
});
