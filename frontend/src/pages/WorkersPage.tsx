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
    refetchInterval: 2000,
  });
  const toggle = useMutation({
    mutationFn: ({ id, name, url, enabled }: WorkerInfo) =>
      api.updateWorker(id, { name, url, enabled: !enabled }),
  });
  const remove = useMutation({ mutationFn: (worker: WorkerInfo) => api.deleteWorker(worker.id) });

  return (
    <Stack>
      <WorkerForm key={editing?.id} editing={editing} onDone={() => setEditing(null)} />
      <ErrorAlert error={workers.error ?? toggle.error ?? remove.error} />
      {workers.data?.map((worker) => (
        <Card key={worker.id} withBorder data-testid={`worker-${worker.id}`}>
          <Group justify="space-between" align="flex-start">
            <WorkerStatus worker={worker} />
            <Group gap="xs">
              <Button size="xs" variant="light" onClick={() => toggle.mutate(worker)}>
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
      const worker = { name, url, api_key: apiKey || null, enabled: editing?.enabled ?? true };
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
            placeholder="Basement PC"
            value={name}
            onChange={(event) => setName(event.currentTarget.value)}
          />
          <TextInput
            label="URL"
            placeholder="http://192.168.1.50:8081"
            value={url}
            onChange={(event) => setUrl(event.currentTarget.value)}
          />
          <TextInput
            label="API key"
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
