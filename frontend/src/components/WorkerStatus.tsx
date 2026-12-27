import { Badge, Group, Text } from "@mantine/core";
import type { WorkerInfo } from "../api/client";
import { formatBytes } from "../format";

/** A worker's name, state and details, shared by the dashboard and the workers page. */
export default function WorkerStatus({ worker }: { worker: WorkerInfo }) {
  return (
    <div>
      <Group gap="xs">
        <Text fw={600}>{worker.name}</Text>
        {worker.enabled ? (
          <Badge variant="light" color={worker.online ? "green" : "red"}>
            {worker.online ? "Online" : "Offline"}
          </Badge>
        ) : (
          <Badge variant="light" color="gray">
            Disabled
          </Badge>
        )}
      </Group>
      <Text size="sm" c="dimmed" className="path">
        {worker.url}
      </Text>
      {worker.encoder !== null && worker.free_disk_bytes !== null && (
        <Text size="sm" c="dimmed">
          Encoder: {worker.encoder} · Free disk: {formatBytes(worker.free_disk_bytes)}
        </Text>
      )}
      {worker.error && (
        <Text size="sm" c="red">
          {worker.error}
        </Text>
      )}
    </div>
  );
}
