import { Badge, Group, Text } from "@mantine/core";
import type { DeviceStats, WorkerInfo } from "../api/client";
import { formatBytes } from "../format";

/** A worker's name, state and details, shared by the dashboard and the workers page. */
export default function WorkerStatus({ worker }: { worker: WorkerInfo }) {
  const [label, color] = getState(worker);
  return (
    <div>
      <Group gap="xs">
        <Text fw={600}>{worker.name}</Text>
        <Badge color={color}>
          {label}
        </Badge>
      </Group>
      <Text size="sm" c="dimmed" className="path">
        {worker.url}
      </Text>
      {worker.encoder !== null && worker.free_disk_bytes !== null && (
        <Text size="sm" c="dimmed">
          Encoder: {worker.encoder} · Free disk: {formatBytes(worker.free_disk_bytes)}
        </Text>
      )}
      {worker.online && worker.stats && (
        <>
          <DeviceLoad name="CPU" stats={worker.stats.cpu} />
          {worker.stats.gpu && <DeviceLoad name="GPU" stats={worker.stats.gpu} />}
        </>
      )}
      {worker.error && (
        <Text size="sm" c="red">
          {worker.error}
        </Text>
      )}
    </div>
  );
}

function DeviceLoad({ name, stats }: { name: string; stats: DeviceStats }) {
  return (
    <Text size="sm" c="dimmed">
      {name}: {Math.round(stats.percent)}%
      {stats.temperature !== null && ` · ${Math.round(stats.temperature)} °C`}
      {` · Memory: ${formatBytes(stats.memory_used_bytes)} of ${formatBytes(stats.memory_total_bytes)}`}
    </Text>
  );
}

function getState({ enabled, paused, online, error, job }: WorkerInfo): [label: string, color: string] {
  if (!enabled) {
    return ["Disabled", "gray"];
  }
  if (online && paused) {
    return [job ? "Pausing after this file" : "Paused", "orange"];
  }
  if (online) {
    return ["Online", "green"];
  }
  // Without an error, the first attempt to connect is still running.
  return error === null ? ["Connecting", "yellow"] : ["Offline", "red"];
}
