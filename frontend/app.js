/** @typedef {import("./api-contract").StatsResponse} StatsResponse */
/** @typedef {import("./api-contract").CurrentJob} CurrentJob */
/** @typedef {import("./api-contract").Progress} Progress */
/** @typedef {import("./api-contract").QueueItem} QueueItem */

const POLL_INTERVAL_MS = 1000;

const STATE_LABELS = {
  rsync_local: "Copying to local storage (rsync)",
  ffmpeg: "Transcoding (ffmpeg)",
  rsync_remote: "Publishing to output (rsync)",
};

const connectionStatus = document.getElementById("connection-status");
const currentEmpty = document.getElementById("current-empty");
const currentDetails = document.getElementById("current-details");
const currentName = document.getElementById("current-name");
const currentSource = document.getElementById("current-source");
const currentSize = document.getElementById("current-size");
const currentState = document.getElementById("current-state");
const currentProgress = document.getElementById("current-progress");
const currentEta = document.getElementById("current-eta");
const progressBar = document.getElementById("progress-bar");
const queueCount = document.getElementById("queue-count");
const queueEmpty = document.getElementById("queue-empty");
const queueList = document.getElementById("queue-list");

/** @param {number} bytes */
function formatBytes(bytes) {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  for (const unit of units) {
    value /= 1024;
    if (value < 1024 || unit === "TiB") {
      return `${value.toFixed(1)} ${unit}`;
    }
  }
  return `${bytes} B`;
}

/** @param {number | null} seconds */
function formatDuration(seconds) {
  if (seconds === null || !Number.isFinite(seconds)) {
    return "—";
  }
  const rounded = Math.max(0, Math.round(seconds));
  if (rounded < 60) {
    return `${rounded}s`;
  }
  const minutes = Math.floor(rounded / 60);
  const remainingSeconds = rounded % 60;
  if (minutes < 60) {
    return `${minutes}m ${remainingSeconds}s`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

/** @param {Progress | null} progress */
function formatProgress(progress) {
  if (progress === null) {
    return "Waiting for progress…";
  }
  let amounts;
  if (progress.unit === "bytes") {
    amounts = `${formatBytes(progress.processed)} / ${formatBytes(progress.total)}`;
  } else {
    amounts = `${formatDuration(progress.processed)} / ${formatDuration(progress.total)}`;
  }
  if (progress.percent !== null) {
    return `${amounts} (${progress.percent.toFixed(1)}%)`;
  }
  return amounts;
}

/** @param {CurrentJob | null} current */
function renderCurrent(current) {
  if (current === null) {
    currentEmpty.hidden = false;
    currentDetails.hidden = true;
    return;
  }

  currentEmpty.hidden = true;
  currentDetails.hidden = false;
  currentName.textContent = current.display_name;
  currentSource.textContent = current.source_path;
  currentSize.textContent = formatBytes(current.size_bytes);
  currentState.textContent = STATE_LABELS[current.state] ?? current.state;
  currentProgress.textContent = formatProgress(current.progress);
  currentEta.textContent = formatDuration(current.progress?.eta_seconds ?? null);
  progressBar.style.width = `${current.progress?.percent ?? 0}%`;
}

/** @param {QueueItem[]} queue */
function renderQueue(queue) {
  queueCount.textContent = String(queue.length);
  queueEmpty.hidden = queue.length !== 0;
  queueList.replaceChildren();

  for (const item of queue) {
    const listItem = document.createElement("li");
    listItem.className = "queue-item";

    const name = document.createElement("span");
    name.className = "queue-name";
    name.textContent = item.display_name;

    const size = document.createElement("span");
    size.className = "queue-size";
    size.textContent = formatBytes(item.size_bytes);

    const source = document.createElement("span");
    source.className = "queue-source";
    source.textContent = item.source_path;

    listItem.append(name, size, source);
    queueList.append(listItem);
  }
}

/** @param {string} message @param {boolean} isError */
function setConnectionStatus(message, isError) {
  connectionStatus.textContent = message;
  connectionStatus.classList.toggle("error", isError);
}

async function refreshStats() {
  try {
    const response = await fetch("/api/stats", { cache: "no-store" });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const stats = /** @type {StatsResponse} */ (await response.json());
    renderCurrent(stats.current);
    renderQueue(stats.queue);
    const updatedAt = new Date(stats.generated_at).toLocaleTimeString();
    setConnectionStatus(`Updated ${updatedAt}`, false);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    setConnectionStatus(`Failed to fetch stats: ${message}`, true);
  } finally {
    window.setTimeout(refreshStats, POLL_INTERVAL_MS);
  }
}

refreshStats();
