import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  NumberInput,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { api, type NotificationContract, type NotificationCreate, type NotificationUpdate } from "../api/client";
import { getErrorMessage } from "../errors";
import { formatLimit } from "../format";

interface NotificationFormState {
  name: string;
  url: string;
  enabled: boolean;
}

const EMPTY_FORM: NotificationFormState = { name: "", url: "", enabled: true };

export default function SettingsPage() {
  const queryClient = useQueryClient();
  const [limit, setLimit] = useState<number | string>(0);
  const [limitMessage, setLimitMessage] = useState<string | null>(null);
  const [limitError, setLimitError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [form, setForm] = useState<NotificationFormState>(EMPTY_FORM);
  const [notificationMessage, setNotificationMessage] = useState<string | null>(null);
  const [notificationError, setNotificationError] = useState<string | null>(null);

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.api.getSettings({ cache: "no-store" })).data,
  });

  useEffect(() => {
    if (settingsQuery.data) {
      setLimit(settingsQuery.data.transfer_limit_kbps);
    }
  }, [settingsQuery.data]);

  const notificationsQuery = useQuery({
    queryKey: ["notifications"],
    queryFn: async () => (await api.api.listNotifications({ cache: "no-store" })).data,
  });

  const saveSettings = useMutation({
    mutationFn: async () => {
      const numeric = typeof limit === "number" ? limit : Number(limit);
      if (!Number.isFinite(numeric) || numeric < 0) {
        throw new Error("Transfer limit must be a non-negative number");
      }
      return (
        await api.api.updateSettings({
          transfer_limit_kbps: Math.floor(numeric),
        })
      ).data;
    },
    onSuccess: async (data) => {
      setLimit(data.transfer_limit_kbps);
      setLimitMessage(`Saved: ${formatLimit(data.transfer_limit_kbps)}`);
      setLimitError(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["settings"] }),
        queryClient.invalidateQueries({ queryKey: ["stats"] }),
      ]);
    },
    onError: (caught) => {
      setLimitError(getErrorMessage(caught));
      setLimitMessage(null);
    },
  });

  const refreshNotifications = async () => {
    await queryClient.invalidateQueries({ queryKey: ["notifications"] });
  };

  const saveNotification = useMutation({
    mutationFn: async () => {
      if (editingId === null) {
        const payload: NotificationCreate = {
          name: form.name,
          url: form.url,
          enabled: form.enabled,
        };
        await api.api.createNotification(payload);
      } else {
        const payload: NotificationUpdate = { name: form.name, enabled: form.enabled };
        if (form.url.trim()) {
          payload.url = form.url;
        }
        await api.api.updateNotification(editingId, payload);
      }
    },
    onSuccess: async () => {
      setNotificationMessage(editingId === null ? "Notification added." : "Notification updated.");
      setNotificationError(null);
      setEditingId(null);
      setForm(EMPTY_FORM);
      await refreshNotifications();
    },
    onError: (caught) => {
      setNotificationError(getErrorMessage(caught));
      setNotificationMessage(null);
    },
  });

  const notificationAction = useMutation({
    mutationFn: async (action: {
      type: "toggle" | "delete" | "test";
      target: NotificationContract;
    }) => {
      if (action.type === "toggle") {
        await api.api.updateNotification(action.target.id, { enabled: !action.target.enabled });
      } else if (action.type === "delete") {
        await api.api.deleteNotification(action.target.id);
      } else {
        return (await api.api.testNotification(action.target.id)).data;
      }
      return null;
    },
    onSuccess: async (result, action) => {
      setNotificationError(null);
      if (action.type === "test" && result) {
        setNotificationMessage(`${action.target.name}: ${result.message}`);
      } else if (action.type === "delete") {
        setNotificationMessage(`${action.target.name} removed.`);
      } else {
        setNotificationMessage(`${action.target.name} updated.`);
      }
      await refreshNotifications();
    },
    onError: (caught) => {
      setNotificationError(getErrorMessage(caught));
      setNotificationMessage(null);
    },
  });

  function startEdit(target: NotificationContract) {
    setEditingId(target.id);
    setForm({ name: target.name, url: "", enabled: target.enabled });
    setNotificationMessage(null);
    setNotificationError(null);
  }

  function cancelEdit() {
    setEditingId(null);
    setForm(EMPTY_FORM);
  }

  const notifications = notificationsQuery.data ?? [];

  return (
    <Stack gap="md">
      <Title order={2}>Settings</Title>

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="xs">
          Global transfer limit
        </Title>
        <Text size="sm" c="dimmed" mb="sm">
          Shared by every upload and download between the server and its workers. 0 means unlimited.
        </Text>
        {limitError ? (
          <Alert color="red" mb="sm">
            {limitError}
          </Alert>
        ) : null}
        {limitMessage ? (
          <Alert color="green" mb="sm">
            {limitMessage}
          </Alert>
        ) : null}
        <Group align="flex-end">
          <NumberInput
            label="Transfer limit (KiB/s)"
            description="0 = unlimited"
            min={0}
            step={128}
            value={limit}
            onChange={setLimit}
            w={220}
          />
          <Button onClick={() => saveSettings.mutate()} loading={saveSettings.isPending}>
            Save limit
          </Button>
        </Group>
        {settingsQuery.data ? (
          <Text size="xs" c="dimmed" mt="xs">
            Current saved limit: {formatLimit(settingsQuery.data.transfer_limit_kbps)}
          </Text>
        ) : null}
      </Card>

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="xs">
          Notifications (Apprise)
        </Title>
        <Text size="sm" c="dimmed" mb="sm">
          Add Apprise URLs such as json://host/path or mailtos://user:password@example.com. Saved URLs are
          never returned by the API.
        </Text>
        {notificationError ? (
          <Alert color="red" mb="sm" title="Notification action failed">
            {notificationError}
          </Alert>
        ) : null}
        {notificationMessage ? (
          <Alert color="green" mb="sm">
            {notificationMessage}
          </Alert>
        ) : null}
        {notificationsQuery.isError ? (
          <Alert color="red" mb="sm" title="Unable to load notifications">
            {getErrorMessage(notificationsQuery.error)}
          </Alert>
        ) : null}

        <Stack gap="sm">
          <Text fw={600}>{editingId === null ? "Add notification target" : "Edit notification target"}</Text>
          <TextInput
            label="Notification name"
            placeholder="Discord alerts"
            value={form.name}
            onChange={(event) => setForm({ ...form, name: event.currentTarget.value })}
            required
          />
          <TextInput
            label="Apprise URL"
            type="password"
            placeholder={editingId === null ? "json://host/path" : "Leave blank to keep current URL"}
            value={form.url}
            onChange={(event) => setForm({ ...form, url: event.currentTarget.value })}
            required={editingId === null}
          />
          <Switch
            label="Notification enabled"
            checked={form.enabled}
            onChange={(event) => setForm({ ...form, enabled: event.currentTarget.checked })}
          />
          <Group>
            <Button onClick={() => saveNotification.mutate()} loading={saveNotification.isPending}>
              {editingId === null ? "Add notification" : "Save notification"}
            </Button>
            {editingId !== null ? (
              <Button variant="default" onClick={cancelEdit}>
                Cancel
              </Button>
            ) : null}
          </Group>
        </Stack>

        <Stack gap="xs" mt="lg">
          {notifications.length === 0 ? (
            <Text c="dimmed" size="sm">
              No notification targets configured.
            </Text>
          ) : (
            notifications.map((target) => (
              <Card key={target.id} withBorder radius="sm" padding="sm" data-testid={`notification-${target.id}`}>
                <Group justify="space-between" align="flex-start">
                  <Stack gap={2}>
                    <Group gap="xs">
                      <Text fw={600} size="sm">
                        {target.name}
                      </Text>
                      <Badge size="xs" color={target.enabled ? "green" : "gray"} variant="light">
                        {target.enabled ? "Enabled" : "Disabled"}
                      </Badge>
                    </Group>
                    <Text size="xs" c="dimmed" className="mono">
                      {target.url_masked}
                    </Text>
                  </Stack>
                  <Group gap="xs">
                    <Button
                      size="xs"
                      variant="light"
                      onClick={() => notificationAction.mutate({ type: "toggle", target })}
                    >
                      {target.enabled ? "Disable" : "Enable"}
                    </Button>
                    <Button
                      size="xs"
                      variant="light"
                      onClick={() => notificationAction.mutate({ type: "test", target })}
                    >
                      Test
                    </Button>
                    <Button size="xs" variant="light" onClick={() => startEdit(target)}>
                      Edit
                    </Button>
                    <Button
                      size="xs"
                      variant="light"
                      color="red"
                      onClick={() => notificationAction.mutate({ type: "delete", target })}
                    >
                      Delete
                    </Button>
                  </Group>
                </Group>
              </Card>
            ))
          )}
        </Stack>
      </Card>
    </Stack>
  );
}
