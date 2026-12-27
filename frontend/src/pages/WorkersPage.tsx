import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { api, type WorkerContract, type WorkerCreate, type WorkerUpdate } from "../api/client";
import { getErrorMessage } from "../errors";
import { formatBytes, formatDateTime } from "../format";

interface WorkerFormState {
  name: string;
  url: string;
  apiKey: string;
  enabled: boolean;
}

const EMPTY_FORM: WorkerFormState = { name: "", url: "", apiKey: "", enabled: true };

export default function WorkersPage() {
  const queryClient = useQueryClient();
  const [editingId, setEditingId] = useState<number | null>(null);
  const [form, setForm] = useState<WorkerFormState>(EMPTY_FORM);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const workersQuery = useQuery({
    queryKey: ["workers"],
    queryFn: async () => (await api.api.listWorkers({ cache: "no-store" })).data,
    refetchInterval: 2000,
  });

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["workers"] }),
      queryClient.invalidateQueries({ queryKey: ["stats"] }),
    ]);
  };

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (editingId === null) {
        const payload: WorkerCreate = {
          name: form.name,
          url: form.url,
          api_key: form.apiKey,
          enabled: form.enabled,
        };
        await api.api.createWorker(payload);
      } else {
        const payload: WorkerUpdate = {
          name: form.name,
          url: form.url,
          enabled: form.enabled,
        };
        if (form.apiKey.trim()) {
          payload.api_key = form.apiKey;
        }
        await api.api.updateWorker(editingId, payload);
      }
    },
    onSuccess: async () => {
      setMessage(editingId === null ? "Worker added." : "Worker updated.");
      setError(null);
      setEditingId(null);
      setForm(EMPTY_FORM);
      await refresh();
    },
    onError: (caught) => {
      setError(getErrorMessage(caught));
      setMessage(null);
    },
  });

  const actionMutation = useMutation({
    mutationFn: async (action: { type: "toggle" | "delete" | "test"; worker: WorkerContract }) => {
      if (action.type === "toggle") {
        await api.api.updateWorker(action.worker.id, { enabled: !action.worker.enabled });
      } else if (action.type === "delete") {
        await api.api.deleteWorker(action.worker.id);
      } else {
        return (await api.api.testWorker(action.worker.id)).data;
      }
      return null;
    },
    onSuccess: async (result, action) => {
      if (action.type === "test" && result && !result.ok) {
        setError(`${action.worker.name}: ${result.message}`);
        setMessage(null);
      } else {
        setError(null);
        if (action.type === "test" && result) {
          setMessage(`${action.worker.name}: ${result.message}`);
        } else if (action.type === "delete") {
          setMessage(`${action.worker.name} removed.`);
        } else {
          setMessage(`${action.worker.name} updated.`);
        }
      }
      await refresh();
    },
    onError: (caught) => {
      setError(getErrorMessage(caught));
      setMessage(null);
    },
  });

  function startEdit(worker: WorkerContract) {
    setEditingId(worker.id);
    setForm({ name: worker.name, url: worker.url, apiKey: "", enabled: worker.enabled });
    setMessage(null);
    setError(null);
  }

  function cancelEdit() {
    setEditingId(null);
    setForm(EMPTY_FORM);
  }

  const workers = workersQuery.data ?? [];

  return (
    <Stack gap="md">
      <Title order={2}>Workers</Title>
      {error ? (
        <Alert color="red" title="Worker action failed">
          {error}
        </Alert>
      ) : null}
      {message ? <Alert color="green">{message}</Alert> : null}
      {workersQuery.isError ? (
        <Alert color="red" title="Unable to load workers">
          {getErrorMessage(workersQuery.error)}
        </Alert>
      ) : null}

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="sm">
          {editingId === null ? "Add worker" : "Edit worker"}
        </Title>
        <Stack gap="sm">
          <TextInput
            label="Name"
            placeholder="Basement PC"
            value={form.name}
            onChange={(event) => setForm({ ...form, name: event.currentTarget.value })}
            required
          />
          <TextInput
            label="URL"
            placeholder="http://192.168.1.50:8081"
            value={form.url}
            onChange={(event) => setForm({ ...form, url: event.currentTarget.value })}
            required
          />
          <TextInput
            label="API key"
            type="password"
            placeholder={editingId === null ? "Worker API key" : "Leave blank to keep current API key"}
            value={form.apiKey}
            onChange={(event) => setForm({ ...form, apiKey: event.currentTarget.value })}
            required={editingId === null}
          />
          <Switch
            label="Enabled"
            checked={form.enabled}
            onChange={(event) => setForm({ ...form, enabled: event.currentTarget.checked })}
          />
          <Group>
            <Button onClick={() => saveMutation.mutate()} loading={saveMutation.isPending}>
              {editingId === null ? "Add worker" : "Save worker"}
            </Button>
            {editingId !== null ? (
              <Button variant="default" onClick={cancelEdit}>
                Cancel
              </Button>
            ) : null}
          </Group>
        </Stack>
      </Card>

      <Stack gap="sm">
        {workers.length === 0 ? (
          <Text c="dimmed">No workers configured yet.</Text>
        ) : (
          workers.map((worker) => (
            <Card key={worker.id} withBorder shadow="sm" radius="md" padding="md" data-testid={`worker-${worker.id}`}>
              <Group justify="space-between" align="flex-start" mb="xs">
                <Stack gap={2}>
                  <Group gap="xs">
                    <Text fw={600}>{worker.name}</Text>
                    <Badge color={worker.online ? "green" : "red"} variant="light">
                      {worker.online ? "Online" : "Offline"}
                    </Badge>
                    {!worker.enabled ? (
                      <Badge color="gray" variant="light">
                        Disabled
                      </Badge>
                    ) : null}
                    {worker.protocol_ok === false ? (
                      <Badge color="orange" variant="light">
                        Incompatible version
                      </Badge>
                    ) : null}
                  </Group>
                  <Text size="sm" className="mono" c="dimmed">
                    {worker.url}
                  </Text>
                </Stack>
                <Group gap="xs">
                  <Button
                    size="xs"
                    variant="light"
                    onClick={() => actionMutation.mutate({ type: "toggle", worker })}
                  >
                    {worker.enabled ? "Disable" : "Enable"}
                  </Button>
                  <Button
                    size="xs"
                    variant="light"
                    onClick={() => actionMutation.mutate({ type: "test", worker })}
                  >
                    Test
                  </Button>
                  <Button size="xs" variant="light" onClick={() => startEdit(worker)}>
                    Edit
                  </Button>
                  <Button
                    size="xs"
                    variant="light"
                    color="red"
                    onClick={() => actionMutation.mutate({ type: "delete", worker })}
                  >
                    Delete
                  </Button>
                </Group>
              </Group>
              <Stack gap={2}>
                <Text size="sm">
                  Version: {worker.version ?? "—"} · Free disk: {formatBytes(worker.free_disk_bytes)} · Current
                  job: {worker.current_job_id !== null ? `#${worker.current_job_id}` : "idle"}
                </Text>
                <Text size="sm" c="dimmed">
                  Last seen: {formatDateTime(worker.last_seen_at)}
                </Text>
                {worker.last_error ? (
                  <Text size="sm" c="red" style={{ overflowWrap: "anywhere" }}>
                    {worker.last_error}
                  </Text>
                ) : null}
              </Stack>
            </Card>
          ))
        )}
      </Stack>
    </Stack>
  );
}
