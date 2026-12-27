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
import {
  api,
  type LibraryContract,
  type NotificationContract,
  type NotificationCreate,
  type NotificationUpdate,
} from "../api/client";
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

  const [libraryName, setLibraryName] = useState("");
  const [libraryPath, setLibraryPath] = useState("");
  const [libraryMessage, setLibraryMessage] = useState<string | null>(null);
  const [libraryError, setLibraryError] = useState<string | null>(null);
  const [outputPath, setOutputPath] = useState("");
  const [outputMessage, setOutputMessage] = useState<string | null>(null);
  const [outputError, setOutputError] = useState<string | null>(null);

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.api.getSettings({ cache: "no-store" })).data,
  });

  useEffect(() => {
    if (settingsQuery.data) {
      setLimit(settingsQuery.data.transfer_limit_kbps);
    }
  }, [settingsQuery.data]);

  const librariesQuery = useQuery({
    queryKey: ["libraries"],
    queryFn: async () => (await api.api.listLibraries({ cache: "no-store" })).data,
  });

  const outputQuery = useQuery({
    queryKey: ["output-directory"],
    queryFn: async () => (await api.api.getOutputDirectory({ cache: "no-store" })).data,
  });

  useEffect(() => {
    if (outputQuery.data) {
      setOutputPath(outputQuery.data.path ?? "");
    }
  }, [outputQuery.data]);

  const addLibrary = useMutation({
    mutationFn: async () => {
      const path = libraryPath.trim();
      if (!path) {
        throw new Error("Library path is required");
      }
      return (
        await api.api.createLibrary({ path, name: libraryName.trim() || undefined })
      ).data;
    },
    onSuccess: async (created) => {
      setLibraryMessage(`Added library ${created.name}.`);
      setLibraryError(null);
      setLibraryName("");
      setLibraryPath("");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["libraries"] }),
        queryClient.invalidateQueries({ queryKey: ["stats"] }),
      ]);
    },
    onError: (caught) => {
      setLibraryError(getErrorMessage(caught));
      setLibraryMessage(null);
    },
  });

  const removeLibrary = useMutation({
    mutationFn: async (library: LibraryContract) => {
      if (
        !window.confirm(
          `Remove library "${library.name}"? Its file and job history will be deleted. Files on disk are not touched.`,
        )
      ) {
        return null;
      }
      await api.api.deleteLibrary(library.id);
      return library;
    },
    onSuccess: async (removed) => {
      if (!removed) {
        return;
      }
      setLibraryMessage(`Removed library ${removed.name}.`);
      setLibraryError(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["libraries"] }),
        queryClient.invalidateQueries({ queryKey: ["stats"] }),
      ]);
    },
    onError: (caught) => {
      setLibraryError(getErrorMessage(caught));
      setLibraryMessage(null);
    },
  });

  const saveOutput = useMutation({
    mutationFn: async () => {
      const path = outputPath.trim();
      if (!path) {
        throw new Error("Output directory path is required");
      }
      const current = outputQuery.data?.path;
      if (current && current !== path) {
        if (
          !window.confirm(
            "Move your existing optimized files first, or they will be transcoded again.",
          )
        ) {
          return null;
        }
      }
      return (await api.api.updateOutputDirectory({ path })).data;
    },
    onSuccess: async (data) => {
      if (!data) {
        return;
      }
      setOutputPath(data.path ?? "");
      setOutputMessage(`Saved output directory: ${data.path}`);
      setOutputError(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["output-directory"] }),
        queryClient.invalidateQueries({ queryKey: ["stats"] }),
        queryClient.invalidateQueries({ queryKey: ["libraries"] }),
      ]);
    },
    onError: (caught) => {
      setOutputError(getErrorMessage(caught));
      setOutputMessage(null);
    },
  });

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
      if (action.type === "test" && result && !result.ok) {
        setNotificationError(`${action.target.name}: ${result.message}`);
        setNotificationMessage(null);
      } else {
        setNotificationError(null);
        if (action.type === "test" && result) {
          setNotificationMessage(`${action.target.name}: ${result.message}`);
        } else if (action.type === "delete") {
          setNotificationMessage(`${action.target.name} removed.`);
        } else {
          setNotificationMessage(`${action.target.name} updated.`);
        }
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
  const libraries = librariesQuery.data ?? [];

  return (
    <Stack gap="md">
      <Title order={2}>Settings</Title>

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="xs">
          Libraries
        </Title>
        <Text size="sm" c="dimmed" mb="sm">
          Media libraries on the server (use container paths when running in Docker). Each library
          becomes a folder name under the output directory.
        </Text>
        {libraryError ? (
          <Alert color="red" mb="sm" title="Library action failed">
            {libraryError}
          </Alert>
        ) : null}
        {libraryMessage ? (
          <Alert color="green" mb="sm">
            {libraryMessage}
          </Alert>
        ) : null}
        {librariesQuery.isError ? (
          <Alert color="red" mb="sm" title="Unable to load libraries">
            {getErrorMessage(librariesQuery.error)}
          </Alert>
        ) : null}
        <Stack gap="sm">
          <Group align="flex-end">
            <TextInput
              label="Library path"
              placeholder="/media/Movies"
              value={libraryPath}
              onChange={(event) => setLibraryPath(event.currentTarget.value)}
              w={320}
              required
            />
            <TextInput
              label="Library name"
              description="Optional; defaults to the folder name"
              placeholder="Movies"
              value={libraryName}
              onChange={(event) => setLibraryName(event.currentTarget.value)}
              w={220}
            />
            <Button onClick={() => addLibrary.mutate()} loading={addLibrary.isPending}>
              Add library
            </Button>
          </Group>
          {libraries.length === 0 ? (
            <Text c="dimmed" size="sm">
              No libraries configured.
            </Text>
          ) : (
            libraries.map((library) => (
              <Card
                key={library.id}
                withBorder
                radius="sm"
                padding="sm"
                data-testid={`library-${library.id}`}
              >
                <Group justify="space-between" align="flex-start">
                  <Stack gap={2}>
                    <Group gap="xs">
                      <Text fw={600} size="sm">
                        {library.name}
                      </Text>
                      <Badge
                        size="xs"
                        color={library.available ? "green" : "red"}
                        variant="light"
                      >
                        {library.available ? "Available" : "Unavailable"}
                      </Badge>
                    </Group>
                    <Text size="xs" c="dimmed" className="mono">
                      {library.path}
                    </Text>
                  </Stack>
                  <Button
                    size="xs"
                    variant="light"
                    color="red"
                    onClick={() => removeLibrary.mutate(library)}
                  >
                    Remove
                  </Button>
                </Group>
              </Card>
            ))
          )}
        </Stack>
      </Card>

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="xs">
          Output directory
        </Title>
        <Text size="sm" c="dimmed" mb="sm">
          Where optimized files are written, on the server (use the container path when running in
          Docker). Changing it re-checks every file; move your existing optimized files first.
        </Text>
        {outputError ? (
          <Alert color="red" mb="sm" title="Output directory action failed">
            {outputError}
          </Alert>
        ) : null}
        {outputMessage ? (
          <Alert color="green" mb="sm">
            {outputMessage}
          </Alert>
        ) : null}
        {outputQuery.isError ? (
          <Alert color="red" mb="sm" title="Unable to load output directory">
            {getErrorMessage(outputQuery.error)}
          </Alert>
        ) : null}
        <Group align="flex-end">
          <TextInput
            label="Output directory path"
            placeholder="/output"
            value={outputPath}
            onChange={(event) => setOutputPath(event.currentTarget.value)}
            w={320}
            required
          />
          <Button onClick={() => saveOutput.mutate()} loading={saveOutput.isPending}>
            Save output directory
          </Button>
        </Group>
        {outputQuery.data?.configured ? (
          <Group gap="xs" mt="xs">
            <Text size="xs" c="dimmed">
              Current saved path: <span className="mono">{outputQuery.data.path}</span>
            </Text>
            <Badge
              size="xs"
              color={outputQuery.data.available ? "green" : "red"}
              variant="light"
            >
              {outputQuery.data.available ? "Available" : "Unavailable"}
            </Badge>
          </Group>
        ) : outputQuery.data ? (
          <Text size="xs" c="orange" mt="xs">
            No output directory is configured yet.
          </Text>
        ) : null}
      </Card>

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
