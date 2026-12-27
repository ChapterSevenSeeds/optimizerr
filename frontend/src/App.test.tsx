import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { createMockState, installMockBackend, type MockState } from "./test/mockBackend";

function renderApp(state: MockState) {
  installMockBackend(state);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <MantineProvider>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </MantineProvider>,
  );
}

describe("Optimizerr frontend", () => {
  let state: MockState;
  beforeEach(() => {
    state = createMockState();
  });

  it("shows stats, workers, transfer limit and retries a failed job", async () => {
    const user = userEvent.setup();
    renderApp(state);

    await screen.findByText("Transcode Me.mkv");
    expect(screen.getAllByText("Worker: Basement PC").length).toBeGreaterThan(0);
    expect(screen.getByTestId("transfer-limit-badge")).toHaveTextContent("Transfer limit: 20,000 KiB/s");
    expect(screen.getByText("Broken Movie.mkv")).toBeInTheDocument();
    expect(screen.getByText("ffmpeg failed: exit status 1")).toBeInTheDocument();
    expect(screen.getByText(/Free disk: 1\.0 GiB/)).toBeInTheDocument();

    const retryButton = screen.getByRole("button", { name: "Retry" });
    await user.click(retryButton);
    await waitFor(() => {
      expect(state.jobs.find((job) => job.id === 4)?.state).toBe("queued");
    });
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    });
    expect(state.calls.some((call) => call.method === "POST" && call.path === "/api/jobs/4/retry")).toBe(true);
  });

  it("groups pending jobs under queued and blocked jobs under errored without a retry button", async () => {
    const base = {
      source_path: "/media/Action/Example.mkv",
      output_path: "/out/Movies/Action/Example - 1080p.mp4",
      progress: null,
      worker_id: null,
      worker_name: null,
      error_string: null,
      next_retry_at: null,
    };
    state.jobs.push(
      { ...base, id: 5, display_name: "Pending Movie.mkv", state: "pending", processing_tries: 0 },
      {
        ...base,
        id: 6,
        display_name: "Blocked Movie.mkv",
        state: "blocked",
        processing_tries: 0,
        error_string: "good output path already exists",
      },
    );
    renderApp(state);
    const queued = await screen.findByTestId("job-column-queued");
    expect(within(queued).getByText("Pending Movie.mkv")).toBeInTheDocument();
    expect(within(queued).getByText("Queued Movie.mkv")).toBeInTheDocument();
    const errored = screen.getByTestId("job-column-errored");
    expect(within(errored).getByText("Blocked Movie.mkv")).toBeInTheDocument();
    expect(within(errored).getByText("good output path already exists")).toBeInTheDocument();
    // Blocked jobs cannot be retried; only the failed job offers Retry.
    expect(within(errored).getAllByRole("button", { name: "Retry" })).toHaveLength(1);
    expect(within(errored).getByText("Blocked")).toBeInTheDocument();
  });

  it("adds, tests, edits, disables and deletes workers", async () => {
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Workers" }));
    await screen.findByText("Basement PC");

    await user.type(screen.getByLabelText(/^Name/), "Media Server");
    await user.type(screen.getByLabelText(/^URL/), "http://192.168.1.60:8081");
    await user.type(screen.getByLabelText(/^API key/), "super-secret-token");
    await user.click(screen.getByRole("button", { name: "Add worker" }));

    await waitFor(() => expect(state.workers).toHaveLength(2));
    const created = state.workers[1];
    expect(created.name).toBe("Media Server");
    expect(created.api_key_set).toBe(true);
    const createCall = state.calls.find((call) => call.method === "POST" && call.path === "/api/workers");
    expect(createCall?.body).toEqual({
      name: "Media Server",
      url: "http://192.168.1.60:8081",
      api_key: "super-secret-token",
      enabled: true,
    });

    const card = await screen.findByTestId(`worker-${created.id}`);
    await within(card).getByRole("button", { name: "Test" }).click();
    expect(await screen.findByText(/Mock worker responded/)).toBeInTheDocument();

    await within(card).getByRole("button", { name: "Edit" }).click();
    const nameInput = screen.getByLabelText(/^Name/);
    expect(nameInput).toHaveValue("Media Server");
    await user.clear(nameInput);
    await user.type(nameInput, "Renamed Server");
    await user.click(screen.getByRole("button", { name: "Save worker" }));
    await waitFor(() => expect(state.workers[1].name).toBe("Renamed Server"));
    const updateCall = state.calls.find(
      (call) => call.method === "PATCH" && call.path === `/api/workers/${created.id}`,
    );
    expect(updateCall?.body).toEqual({
      name: "Renamed Server",
      url: "http://192.168.1.60:8081",
      enabled: true,
    });
    expect(JSON.stringify(updateCall?.body)).not.toContain("super-secret-token");

    const renamedCard = await screen.findByTestId(`worker-${created.id}`);
    await within(renamedCard).getByRole("button", { name: "Disable" }).click();
    await waitFor(() => expect(state.workers[1].enabled).toBe(false));
    await waitFor(() => expect(within(screen.getByTestId(`worker-${created.id}`)).getByRole("button", { name: "Enable" })).toBeInTheDocument());

    await within(screen.getByTestId(`worker-${created.id}`)).getByRole("button", { name: "Delete" }).click();
    await waitFor(() => expect(state.workers).toHaveLength(1));
    expect(screen.queryByTestId(`worker-${created.id}`)).not.toBeInTheDocument();
  });

  it("shows validation errors from worker creation", async () => {
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Workers" }));
    await screen.findByText("Basement PC");
    await user.type(screen.getByLabelText(/^Name/), "Bad");
    await user.type(screen.getByLabelText(/^URL/), "ftp://bad");
    await user.type(screen.getByLabelText(/^API key/), "some-token");
    await user.click(screen.getByRole("button", { name: "Add worker" }));
    expect(await screen.findByText("Worker URL must start with http:// or https://")).toBeInTheDocument();
    expect(state.workers).toHaveLength(1);
  });

  it("saves the global transfer limit", async () => {
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    const limitInput = await screen.findByLabelText("Transfer limit (KiB/s)");
    await waitFor(() => expect(limitInput).toHaveValue("20000"));
    await user.clear(limitInput);
    await user.type(limitInput, "512");
    await user.click(screen.getByRole("button", { name: "Save limit" }));
    await waitFor(() => expect(state.transfer_limit_kbps).toBe(512));
    expect(await screen.findByText("Saved: 512 KiB/s")).toBeInTheDocument();
    const putCall = state.calls.find((call) => call.method === "PUT" && call.path === "/api/settings");
    expect(putCall?.body).toEqual({ transfer_limit_kbps: 512 });

    await user.click(screen.getByRole("tab", { name: "Dashboard" }));
    expect(await screen.findByTestId("transfer-limit-badge")).toHaveTextContent("Transfer limit: 512 KiB/s");
  });

  it("manages notification targets including masked URLs and test actions", async () => {
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    await screen.findByText("Existing alerts");

    await user.type(screen.getByLabelText(/^Notification name/), "New Hook");
    await user.type(screen.getByLabelText(/^Apprise URL/), "json://alerts.example/hook");
    await user.click(screen.getByRole("button", { name: "Add notification" }));
    await waitFor(() => expect(state.notifications).toHaveLength(2));
    expect(state.notifications[1].url_masked).toBe("json://\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022");
    const createCall = state.calls.find(
      (call) => call.method === "POST" && call.path === "/api/notifications",
    );
    expect(createCall?.body).toEqual({
      name: "New Hook",
      url: "json://alerts.example/hook",
      enabled: true,
    });

    const newCard = await screen.findByTestId(`notification-${state.notifications[1].id}`);
    expect(within(newCard).queryByText(/alerts\.example/)).not.toBeInTheDocument();
    await within(newCard).getByRole("button", { name: "Test" }).click();
    expect(await screen.findByText(/Mock notification sent/)).toBeInTheDocument();

    await within(newCard).getByRole("button", { name: "Edit" }).click();
    const nameInput = screen.getByLabelText(/^Notification name/);
    await user.clear(nameInput);
    await user.type(nameInput, "Renamed Hook");
    await user.click(screen.getByRole("button", { name: "Save notification" }));
    await waitFor(() => expect(state.notifications[1].name).toBe("Renamed Hook"));
    const patchCall = state.calls.find(
      (call) =>
        call.method === "PATCH" && call.path === `/api/notifications/${state.notifications[1].id}`,
    );
    expect(patchCall?.body).toEqual({ name: "Renamed Hook", enabled: true });

    const renamedCard = await screen.findByTestId(`notification-${state.notifications[1].id}`);
    await within(renamedCard).getByRole("button", { name: "Disable" }).click();
    await waitFor(() => expect(state.notifications[1].enabled).toBe(false));
    const disabledCard = await screen.findByTestId(`notification-${state.notifications[1].id}`);
    await within(disabledCard).getByRole("button", { name: "Delete" }).click();
    await waitFor(() => expect(state.notifications).toHaveLength(1));
    expect(screen.queryByTestId(`notification-${state.notifications[0].id === 1 ? "100" : "1"}`)).not.toBeInTheDocument();
  });

  it("shows an error when a notification URL is rejected", async () => {
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    await screen.findByText("Existing alerts");
    await user.type(screen.getByLabelText(/^Notification name/), "Bad Hook");
    await user.type(screen.getByLabelText(/^Apprise URL/), "not-a-url");
    await user.click(screen.getByRole("button", { name: "Add notification" }));
    expect(await screen.findByText("Invalid Apprise notification URL")).toBeInTheDocument();
  });

  it("shows waiting reasons for queued jobs", async () => {
    state.jobs[1].error_string = "No available worker has enough free disk space";
    renderApp(state);
    const queued = await screen.findByTestId("job-column-queued");
    expect(
      await within(queued).findByText("No available worker has enough free disk space"),
    ).toBeInTheDocument();
  });

  it("shows failed notification and worker tests as errors, not successes", async () => {
    state.notification_test_result = { ok: false, message: "Delivery failed: rejected" };
    state.worker_test_result = { ok: false, message: "Worker rejected the API key" };
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    const notificationCard = await screen.findByTestId("notification-1");
    await within(notificationCard).getByRole("button", { name: "Test" }).click();
    expect(await screen.findByText(/Delivery failed: rejected/)).toBeInTheDocument();
    expect(await screen.findByText("Notification action failed")).toBeInTheDocument();
    expect(screen.queryByText(/Mock notification sent/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Workers" }));
    const workerCard = await screen.findByTestId("worker-1");
    await within(workerCard).getByRole("button", { name: "Test" }).click();
    expect(await screen.findByText(/Worker rejected the API key/)).toBeInTheDocument();
    expect(await screen.findByText("Worker action failed")).toBeInTheDocument();
    expect(screen.queryByText(/Mock worker responded/)).not.toBeInTheDocument();
  });

  it("manages libraries and the output directory in settings", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderApp(state);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    const libraryCard = await screen.findByTestId("library-1");
    expect(within(libraryCard).getByText("/media/Movies")).toBeInTheDocument();
    expect(within(libraryCard).getByText("Available")).toBeInTheDocument();

    await user.type(screen.getByLabelText(/^Library path/), "/media/TV");
    await user.type(screen.getByLabelText(/^Library name/), "TV");
    await user.click(screen.getByRole("button", { name: "Add library" }));
    await waitFor(() => expect(state.libraries).toHaveLength(2));
    expect(state.libraries[1]).toMatchObject({ name: "TV", path: "/media/TV", available: true });
    expect(await screen.findByText("Added library TV.")).toBeInTheDocument();

    await user.type(screen.getByLabelText(/^Library path/), "/media/Dup");
    await user.type(screen.getByLabelText(/^Library name/), "TV");
    await user.click(screen.getByRole("button", { name: "Add library" }));
    expect(await screen.findByText("A library named 'TV' already exists")).toBeInTheDocument();
    expect(state.libraries).toHaveLength(2);

    const tvCard = await screen.findByTestId(`library-${state.libraries[1].id}`);
    await within(tvCard).getByRole("button", { name: "Remove" }).click();
    await waitFor(() => expect(state.libraries).toHaveLength(1));
    expect(confirmSpy).toHaveBeenCalledWith(expect.stringContaining("TV"));

    const outputInput = screen.getByLabelText(/^Output directory path/);
    await waitFor(() => expect(outputInput).toHaveValue("/out"));
    await user.clear(outputInput);
    await user.type(outputInput, "/new-out");
    await user.click(screen.getByRole("button", { name: "Save output directory" }));
    await waitFor(() => expect(state.output_directory.path).toBe("/new-out"));
    expect(confirmSpy).toHaveBeenCalledWith(
      "Move your existing optimized files first, or they will be transcoded again.",
    );
    expect(await screen.findByText("Saved output directory: /new-out")).toBeInTheDocument();
    expect(confirmSpy).toHaveBeenCalledTimes(2);
    confirmSpy.mockRestore();
  });

  it("shows queued and errored totals and truncated list labels", async () => {
    state.total_queued_jobs = 250;
    state.total_errored_jobs = 180;
    renderApp(state);
    const queued = await screen.findByTestId("job-column-queued");
    expect(within(queued).getByText("250")).toBeInTheDocument();
    expect(within(queued).getByText("Showing the next 1 of 250.")).toBeInTheDocument();
    const errored = screen.getByTestId("job-column-errored");
    expect(within(errored).getByText("180")).toBeInTheDocument();
    expect(within(errored).getByText("Showing 1 of 180.")).toBeInTheDocument();
  });

  it("shows a setup banner when storage is missing or unavailable", async () => {
    state.libraries = [];
    state.output_directory = { path: null, configured: false, available: false };
    const first = renderApp(state);
    const banner = await screen.findByTestId("setup-banner");
    expect(banner).toHaveTextContent("No libraries are configured");
    expect(banner).toHaveTextContent("No output directory is configured");
    first.unmount();

    const secondState = createMockState();
    secondState.libraries = [{ id: 1, name: "Movies", path: "/media/Movies", available: false }];
    secondState.output_directory = { path: "/out", configured: true, available: false };
    renderApp(secondState);
    const secondBanner = await screen.findByTestId("setup-banner");
    expect(secondBanner).toHaveTextContent("Unavailable libraries: Movies");
    expect(secondBanner).toHaveTextContent("Output directory is unavailable");
  });
});

