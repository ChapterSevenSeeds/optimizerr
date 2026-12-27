import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, Card, Group, Stack, TextInput, Title } from "@mantine/core";
import { api, type WorkerInfo } from "../api/client";
import ErrorAlert from "../components/ErrorAlert";
import WorkerStatus from "../components/WorkerStatus";

export default function WorkersPage() {
  const [editing, setEditing] = useState<WorkerInfo | null>(null);
  const workers = useQuery({
    queryKey: ["workers"],
    queryFn: async () => (await api.listWorkers()).data,
  });
  const toggle = useMutation({
    mutationFn: ({ id, name, url, enabled }: WorkerInfo) =>
      api.updateWorker(id, { name, url, enabled: !enabled }),
  });
  const pause = useMutation({
    mutationFn: ({ id, paused }: WorkerInfo) => (paused ? api.resumeWorker(id) : api.pauseWorker(id)),
  });
  const remove = useMutation({ mutationFn: (worker: WorkerInfo) => api.deleteWorker(worker.id) });

  return (
    <Stack>
      <WorkerForm key={editing?.id} editing={editing} onDone={() => setEditing(null)} />
      <ErrorAlert error={workers.error ?? pause.error ?? toggle.error ?? remove.error} />
      {workers.data?.map((worker) => (
        <Card key={worker.id} withBorder data-testid={`worker-${worker.id}`}>
          <Group justify="space-between" align="flex-start">
            <WorkerStatus worker={worker} />
            <Group gap="xs">
              {worker.enabled && (
                <Button
                  size="xs"
                  variant="light"
                  title={worker.paused ? undefined : "Finish the current file, then take no new ones"}
                  onClick={() => pause.mutate(worker)}
                >
                  {worker.paused ? "Resume" : "Pause"}
                </Button>
              )}
              <Button
                size="xs"
                variant="light"
                title={worker.enabled ? "Stop now and put the current file back in the queue" : undefined}
                onClick={() => toggle.mutate(worker)}
              >
                {worker.enabled ? "Disable" : "Enable"}
              </Button>
              <Button size="xs" variant="light" onClick={() => setEditing(worker)}>
                Edit
              </Button>
              <Button size="xs" variant="light" color="red" onClick={() => remove.mutate(worker)}>
                Delete
              </Button>
            </Group>
          </Group>
        </Card>
      ))}
    </Stack>
  );
}

function WorkerForm({ editing, onDone }: { editing: WorkerInfo | null; onDone: () => void }) {
  const [name, setName] = useState(editing?.name ?? "");
  const [url, setUrl] = useState(editing?.url ?? "");
  const [apiKey, setApiKey] = useState("");
  const save = useMutation({
    mutationFn: async () => {
      const worker = { name, url, api_key: apiKey || null, enabled: editing?.enabled ?? false };
      return editing ? api.updateWorker(editing.id, worker) : api.createWorker(worker);
    },
    onSuccess: () => {
      setName("");
      setUrl("");
      setApiKey("");
      onDone();
    },
  });

  return (
    <Card withBorder>
      <Stack gap="sm">
        <Title order={3} size="h4">
          {editing ? `Edit ${editing.name}` : "Add worker"}
        </Title>
        <Group align="flex-end">
          <TextInput
            label="Name"
            style={{ flex: "1 1 200px" }}
            placeholder="Basement PC"
            value={name}
            onChange={(event) => setName(event.currentTarget.value)}
          />
          <TextInput
            label="URL"
            style={{ flex: "2 1 280px" }}
            placeholder="http://192.168.1.50:8081"
            value={url}
            onChange={(event) => setUrl(event.currentTarget.value)}
          />
          <TextInput
            label="API key"
            style={{ flex: "1 1 200px" }}
            type="password"
            placeholder={editing ? "Unchanged" : "The worker_api_key"}
            value={apiKey}
            onChange={(event) => setApiKey(event.currentTarget.value)}
          />
          <Button onClick={() => save.mutate()} loading={save.isPending}>
            Save worker
          </Button>
          {editing && (
            <Button variant="default" onClick={onDone}>
              Cancel
            </Button>
          )}
        </Group>
        <ErrorAlert error={save.error} />
      </Stack>
    </Card>
  );
}
