import { MantineProvider } from "@mantine/core";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { createQueryClient } from "./api/client";
import App from "./App";
import { createBackend, installBackend, UPDATED_AT, type Backend } from "./test/mockBackend";

let backend: Backend;
beforeEach(() => {
  backend = createBackend();
  installBackend(backend);
});

async function openApp(tab = "Dashboard") {
  const user = userEvent.setup();
  render(
    <MantineProvider env="test">
      <QueryClientProvider client={createQueryClient()}>
        <App />
      </QueryClientProvider>
    </MantineProvider>,
  );
  await user.click(screen.getByRole("tab", { name: tab }));
  return user;
}

it("shows workers with their current file, and files by status", async () => {
  await openApp();
  const worker = await screen.findByTestId("worker-1");
  expect(worker).toHaveTextContent("Eraserhead.mkv");
  expect(worker).toHaveTextContent("20.0 GiB · Transcoding · 25% · 1h 30m left");
  expect(worker).toHaveTextContent("Encoder: h264_nvenc · Free disk: 100.0 GiB");
  expect(worker).toHaveTextContent("CPU: 12% · Memory: 10.0 GiB of 32.0 GiB");
  expect(worker).toHaveTextContent("GPU: 45% · 61 °C · Memory: 2.0 GiB of 16.0 GiB");
  expect(await screen.findByText("Alien.mkv")).toBeInTheDocument();
  expect(screen.getByTestId("column-finished")).toHaveTextContent("Casablanca.mkv/media/Movies");
  expect(screen.getByTestId("column-finished")).toHaveTextContent("9.0 GiB");
  expect(screen.getByTestId("column-finished")).toHaveTextContent(/Finished at: .*24.*2026.*30/);
  expect(screen.getByTestId("column-finished")).toHaveTextContent("Took 2m");
  expect(screen.getByTestId("column-queued")).toHaveTextContent("Queued at: ");
  expect(screen.getByTestId("column-queued")).not.toHaveTextContent("Took");
  expect(screen.getByTestId("column-errored")).toHaveTextContent("Took 42s");
  expect(screen.getByTestId("column-errored")).toHaveTextContent("ffmpeg failed: broken");
  expect(screen.queryByText("Setup needed")).not.toBeInTheDocument();
});

it("filters queued files and moves one in the queue", async () => {
  const user = await openApp();
  const queued = within(screen.getByTestId("column-queued"));
  await queued.findByText("Alien.mkv");
  await user.type(queued.getByLabelText("Filter queued files"), "braz");
  await waitFor(() => expect(queued.queryByText("Alien.mkv")).not.toBeInTheDocument());

  await user.click(queued.getByRole("button", { name: "Actions for Brazil.mkv" }));
  await user.click(await screen.findByRole("menuitem", { name: "Move to top" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([["POST", "/api/files/2/move", { to: "top" }]]),
  );
});

it("offers all queue actions, and marks a file as finished", async () => {
  const user = await openApp();
  const queued = within(screen.getByTestId("column-queued"));
  await queued.findByText("Alien.mkv");
  await user.click(queued.getByRole("button", { name: "Actions for Alien.mkv" }));
  const items = await screen.findAllByRole("menuitem");
  expect(items.map((item) => item.textContent)).toEqual([
    "Move up one",
    "Move down one",
    "Move to top",
    "Move to bottom",
    "Mark as finished",
  ]);
  await user.click(items[4]);
  await waitFor(() => expect(backend.changes).toEqual([["POST", "/api/files/1/finish", null]]));
});

it("splits long lists into pages", async () => {
  backend.files.queued.push({ id: 6, path: "/media/Movies/Clue.mkv", size_bytes: 700 * 1024 ** 2, error: null, updated_at: UPDATED_AT, processing_seconds: null });
  const user = await openApp();
  const queued = within(screen.getByTestId("column-queued"));
  await user.click(await queued.findByRole("button", { name: "2" }));
  expect(await queued.findByText("Clue.mkv")).toBeInTheDocument();
  expect(queued.queryByText("Alien.mkv")).not.toBeInTheDocument();

  // The last page disappears together with its only file.
  backend.files.queued.pop();
  act(() => backend.socket!.receive({ action: "files_changed", payload: null }));
  expect(await queued.findByText("Alien.mkv")).toBeInTheDocument();
  await waitFor(() => expect(queued.queryByRole("button", { name: "2" })).not.toBeInTheDocument());
});

it("requeues an errored file and shows why a request was refused", async () => {
  backend.responses["POST /api/files/4/requeue"] = {
    status: 409,
    body: { detail: "The file is no longer finished or errored" },
  };
  const user = await openApp();
  const errored = within(screen.getByTestId("column-errored"));
  await errored.findByText("Dune.mkv");
  await user.click(errored.getByRole("button", { name: "Actions for Dune.mkv" }));
  await user.click(await screen.findByRole("menuitem", { name: "Requeue at the bottom" }));
  expect(await screen.findByText("The file is no longer finished or errored")).toBeInTheDocument();
  expect(backend.changes).toEqual([["POST", "/api/files/4/requeue", { to: "bottom" }]]);
});

it("queues a finished file again", async () => {
  const user = await openApp();
  const finished = within(screen.getByTestId("column-finished"));
  await finished.findByText("Casablanca.mkv");
  await user.click(finished.getByRole("button", { name: "Actions for Casablanca.mkv" }));
  await user.click(await screen.findByRole("menuitem", { name: "Requeue at the top" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([["POST", "/api/files/3/requeue", { to: "top" }]]),
  );
});

it("shows whether a worker is connected", async () => {
  const [worker] = backend.workers;
  backend.workers = [
    { ...worker, id: 1, online: false },
    { ...worker, id: 2, online: false, error: "Connection refused" },
    { ...worker, id: 3, online: false, enabled: false },
    { ...worker, id: 4, paused: true },
    { ...worker, id: 5, paused: true, job: null },
  ];
  await openApp();
  expect(await screen.findByTestId("worker-1")).toHaveTextContent("Connecting");
  expect(screen.getByTestId("worker-2")).toHaveTextContent("Offline");
  expect(screen.getByTestId("worker-3")).toHaveTextContent("Disabled");
  expect(screen.getByTestId("worker-4")).toHaveTextContent("Pausing after this file");
  expect(screen.getByTestId("worker-5")).toHaveTextContent("Paused");
});

it("shows no load for workers without stats", async () => {
  backend.workers[0].stats = null;
  await openApp();
  expect(await screen.findByTestId("worker-1")).not.toHaveTextContent("CPU");
});

it("explains what is missing in the setup", async () => {
  backend.workers = [];
  backend.libraries[0].available = false;
  backend.settings.output_dir_available = false;
  await openApp();
  expect(await screen.findByText(/No workers yet/)).toBeInTheDocument();
  expect(await screen.findByText(/Library Movies is missing or empty/)).toBeInTheDocument();
  expect(await screen.findByText(/output directory is missing: \/output/)).toBeInTheDocument();
});

it("starts the workers when that does not happen automatically", async () => {
  backend.settings.workers_started = false;
  const user = await openApp();
  await user.click(await screen.findByRole("button", { name: "Start workers" }));
  expect(backend.changes).toEqual([["POST", "/api/workers/start", null]]);
});

it("shows what the server sends, and loads everything again when it is back", async () => {
  await openApp();
  await screen.findByText("Eraserhead.mkv");

  const [worker] = backend.workers;
  const job = { ...worker.job, path: "/media/Movies/Fargo.mkv" };
  act(() => backend.socket!.receive({ action: "workers", payload: [{ ...worker, job }] }));
  expect(await screen.findByText("Fargo.mkv")).toBeInTheDocument();

  backend.files.finished = [{ id: 5, path: "/media/Movies/Heat.mkv", size_bytes: 700 * 1024 ** 2, error: null, updated_at: UPDATED_AT, processing_seconds: null }];
  act(() => backend.socket!.receive({ action: "files_changed", payload: null }));
  expect(await screen.findByText("Heat.mkv")).toBeInTheDocument();

  const lost = backend.socket!;
  act(() => lost.onclose({ code: 1006 }));
  expect(await screen.findByText(/Lost the connection to the server/)).toBeInTheDocument();
  backend.workers[0].job!.path = "/media/Movies/Gattaca.mkv";
  await waitFor(() => expect(backend.socket).not.toBe(lost), { timeout: 3000 });
  act(() => backend.socket!.onopen());
  expect(await screen.findByText("Gattaca.mkv")).toBeInTheDocument();
  expect(screen.queryByText(/Lost the connection to the server/)).not.toBeInTheDocument();
});

it("adds, edits, disables and deletes workers", async () => {
  const user = await openApp("Workers");
  await user.type(screen.getByLabelText("Name"), "Laptop");
  await user.type(screen.getByLabelText("URL"), "http://laptop:8081");
  await user.type(screen.getByLabelText("API key"), "secret-key");
  await user.click(screen.getByRole("button", { name: "Save worker" }));
  await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue(""));

  const worker = within(await screen.findByTestId("worker-1"));
  await user.click(worker.getByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Name"), " 2");
  await user.click(screen.getByRole("button", { name: "Save worker" }));
  await screen.findByText("Add worker");
  await user.click(worker.getByRole("button", { name: "Disable" }));
  await user.click(worker.getByRole("button", { name: "Delete" }));

  const url = "http://192.168.1.50:8081";
  await waitFor(() =>
    expect(backend.changes).toEqual([
      [
        "POST",
        "/api/workers",
        { name: "Laptop", url: "http://laptop:8081", api_key: "secret-key", enabled: false },
      ],
      ["PUT", "/api/workers/1", { name: "Basement PC 2", url, api_key: null, enabled: true }],
      ["PUT", "/api/workers/1", { name: "Basement PC", url, enabled: false }],
      ["DELETE", "/api/workers/1", null],
    ]),
  );
});

it("pauses and resumes workers", async () => {
  backend.workers.push({ ...backend.workers[0], id: 2, paused: true });
  const user = await openApp("Workers");
  await user.click(within(await screen.findByTestId("worker-1")).getByRole("button", { name: "Pause" }));
  await user.click(within(screen.getByTestId("worker-2")).getByRole("button", { name: "Resume" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([
      ["POST", "/api/workers/1/pause", null],
      ["POST", "/api/workers/2/resume", null],
    ]),
  );
});

it("shows validation errors", async () => {
  backend.responses["POST /api/workers"] = {
    status: 422,
    body: { detail: [{ loc: ["body", "url"], msg: "String should match pattern" }] },
  };
  const user = await openApp("Workers");
  await user.click(screen.getByRole("button", { name: "Save worker" }));
  expect(await screen.findByText("url: String should match pattern")).toBeInTheDocument();
});

it("adds and removes libraries", async () => {
  vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const user = await openApp("Settings");
  await user.type(screen.getByLabelText("Library name"), "TV");
  await user.type(screen.getByLabelText("Library path"), "/media/TV");
  await user.click(screen.getByRole("button", { name: "Add library" }));

  const library = within(await screen.findByTestId("library-1"));
  expect(library.getByText("1,234 videos in 56 folders, 7.5 TiB")).toBeInTheDocument();
  await user.click(library.getByRole("button", { name: "Remove" }));
  await user.click(library.getByRole("button", { name: "Remove" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([
      ["POST", "/api/libraries", { name: "TV", path: "/media/TV" }],
      ["DELETE", "/api/libraries/1", null],
    ]),
  );
});

it("changes the settings", async () => {
  const user = await openApp("Settings");
  const input = await screen.findByLabelText("Transfer limit (KiB/s)");
  expect(input).toHaveValue("20000");
  await user.clear(input);
  await user.type(input, "512");
  await user.click(screen.getByRole("switch", { name: /Start workers automatically/ }));
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByText("Saved")).toBeInTheDocument();
  const settings = {
    transfer_limit_kbps: 512,
    scan_interval_seconds: 300,
    settle_seconds: 10,
    start_workers_automatically: false,
  };
  expect(backend.changes).toEqual([["PUT", "/api/settings", settings]]);
});

it("adds and tests notifications", async () => {
  backend.responses["POST /api/notifications/1/test"] = {
    status: 200,
    body: { ok: false, message: "Rejected" },
  };
  const user = await openApp("Settings");
  await user.type(screen.getByLabelText("Notification name"), "Hook");
  await user.type(screen.getByLabelText("Apprise URL"), "json://host");
  await user.click(screen.getByRole("button", { name: "Add notification" }));

  const target = within(await screen.findByTestId("notification-1"));
  await user.click(target.getByRole("button", { name: "Test" }));
  expect(await screen.findByText("Rejected")).toBeInTheDocument();
  await user.click(target.getByRole("button", { name: "Disable" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([
      ["POST", "/api/notifications", { name: "Hook", url: "json://host" }],
      ["POST", "/api/notifications/1/test", null],
      ["PUT", "/api/notifications/1", { name: "Discord", enabled: false }],
    ]),
  );
});
