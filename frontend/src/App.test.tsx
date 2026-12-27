import { MantineProvider } from "@mantine/core";
import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { createQueryClient } from "./api/client";
import App from "./App";
import { createBackend, installBackend, type Backend } from "./test/mockBackend";

let backend: Backend;
beforeEach(() => {
  backend = createBackend();
  installBackend(backend);
});

async function openApp(tab = "Dashboard") {
  const user = userEvent.setup();
  render(
    <MantineProvider>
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
  expect(worker).toHaveTextContent("Transcoding · 25% · 1h 30m left");
  expect(worker).toHaveTextContent("Encoder: h264_nvenc · Free disk: 100.0 GiB");
  expect(await screen.findByText("Alien.mkv")).toBeInTheDocument();
  expect(screen.getByTestId("column-finished")).toHaveTextContent("Casablanca.mkv");
  expect(screen.getByTestId("column-errored")).toHaveTextContent("ffmpeg failed: broken");
  expect(screen.queryByText("Setup needed")).not.toBeInTheDocument();
});

it("filters queued files and marks one as finished", async () => {
  const user = await openApp();
  const queued = within(screen.getByTestId("column-queued"));
  await queued.findByText("Alien.mkv");
  await user.type(queued.getByLabelText("Filter queued files"), "braz");
  await waitFor(() => expect(queued.queryByText("Alien.mkv")).not.toBeInTheDocument());

  await user.click(queued.getByRole("button", { name: "Mark as finished" }));
  expect(backend.changes).toEqual([["POST", "/api/files/2/finish", null]]);
});

it("retries an errored file and shows why a request was refused", async () => {
  backend.responses["POST /api/files/4/retry"] = {
    status: 409,
    body: { detail: "The file is no longer errored" },
  };
  const user = await openApp();
  await user.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByText("The file is no longer errored")).toBeInTheDocument();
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
        { name: "Laptop", url: "http://laptop:8081", api_key: "secret-key", enabled: true },
      ],
      ["PUT", "/api/workers/1", { name: "Basement PC 2", url, api_key: null, enabled: true }],
      ["PUT", "/api/workers/1", { name: "Basement PC", url, enabled: false }],
      ["DELETE", "/api/workers/1", null],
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
  await user.click(library.getByRole("button", { name: "Remove" }));
  await user.click(library.getByRole("button", { name: "Remove" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([
      ["POST", "/api/libraries", { name: "TV", path: "/media/TV" }],
      ["DELETE", "/api/libraries/1", null],
    ]),
  );
});

it("changes the transfer limit", async () => {
  const user = await openApp("Settings");
  const input = screen.getByLabelText("Transfer limit (KiB/s)");
  await waitFor(() => expect(input).toHaveValue("20000"));
  await user.clear(input);
  await user.type(input, "512");
  await user.click(screen.getByRole("button", { name: "Save limit" }));
  await waitFor(() =>
    expect(backend.changes).toEqual([["PUT", "/api/settings", { transfer_limit_kbps: 512 }]]),
  );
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
