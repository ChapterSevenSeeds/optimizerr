import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Badge, Button, Card, Group, Stack, Text, TextInput, Title } from "@mantine/core";
import { api, type NotificationInfo } from "../../api/client";
import ErrorAlert from "../../components/ErrorAlert";

export default function NotificationsCard() {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const notifications = useQuery({
    queryKey: ["notifications"],
    queryFn: async () => (await api.listNotifications()).data,
  });
  const add = useMutation({
    mutationFn: () => api.createNotification({ name, url }),
    onSuccess: () => {
      setName("");
      setUrl("");
    },
  });
  const toggle = useMutation({
    mutationFn: (target: NotificationInfo) =>
      api.updateNotification(target.id, { name: target.name, enabled: !target.enabled }),
  });
  const remove = useMutation({
    mutationFn: (target: NotificationInfo) => api.deleteNotification(target.id),
  });
  const test = useMutation({
    mutationFn: async (target: NotificationInfo) => (await api.testNotification(target.id)).data,
  });

  return (
    <Card withBorder>
      <Stack gap="sm">
        <div>
          <Title order={3} size="h4">
            Notifications
          </Title>
          <Text size="sm" c="dimmed">
            Apprise URLs, for example json://host/path. Saved URLs are never shown again.
          </Text>
        </div>
        <Group align="flex-end">
          <TextInput
            label="Notification name"
            style={{ flex: "1 1 200px" }}
            placeholder="Discord"
            value={name}
            onChange={(event) => setName(event.currentTarget.value)}
          />
          <TextInput
            label="Apprise URL"
            style={{ flex: "3 1 280px" }}
            type="password"
            value={url}
            onChange={(event) => setUrl(event.currentTarget.value)}
          />
          <Button onClick={() => add.mutate()} loading={add.isPending}>
            Add notification
          </Button>
        </Group>
        <ErrorAlert error={notifications.error ?? add.error ?? toggle.error ?? remove.error ?? test.error} />
        {test.data && <Alert color={test.data.ok ? "green" : "red"}>{test.data.message}</Alert>}
        {notifications.data?.map((target) => (
          <Group key={target.id} justify="space-between" data-testid={`notification-${target.id}`}>
            <div>
              <Group gap="xs">
                <Text fw={600}>{target.name}</Text>
                {!target.enabled && <Badge color="gray">Disabled</Badge>}
              </Group>
              <Text size="sm" c="dimmed" className="path">
                {target.url_masked}
              </Text>
            </div>
            <Group gap="xs">
              <Button size="xs" variant="light" onClick={() => toggle.mutate(target)}>
                {target.enabled ? "Disable" : "Enable"}
              </Button>
              <Button size="xs" variant="light" onClick={() => test.mutate(target)}>
                Test
              </Button>
              <Button size="xs" variant="light" color="red" onClick={() => remove.mutate(target)}>
                Delete
              </Button>
            </Group>
          </Group>
        ))}
      </Stack>
    </Card>
  );
}
