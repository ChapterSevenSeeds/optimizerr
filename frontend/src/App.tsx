import { useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Card,
  Container,
  Group,
  List,
  Progress as MantineProgress,
  SimpleGrid,
  Stack,
  Text,
  Title,
} from "@mantine/core";
import { api, type CurrentJobContract, type StatsResponseContract } from "./api/client";
import { formatBytes, formatDuration, formatProgress } from "./format";

const POLL_INTERVAL_MS = 1000;

const STATE_LABELS: Record<string, string> = {
  copy_local: "Copying to local storage",
  ffmpeg: "Transcoding (ffmpeg)",
  copy_remote: "Publishing to output",
};

function CurrentJobCard({ current }: { current: CurrentJobContract | null }) {
  if (current === null) {
    return (
      <Card withBorder shadow="sm" radius="md" padding="lg">
        <Title order={3} mb="md">
          Current job
        </Title>
        <Text c="dimmed">No job is currently processing.</Text>
      </Card>
    );
  }

  const percent = current.progress?.percent ?? 0;

  return (
    <Card withBorder shadow="sm" radius="md" padding="lg">
      <Group justify="space-between" mb="md">
        <Title order={3}>Current job</Title>
        <Badge variant="light">{STATE_LABELS[current.state] ?? current.state}</Badge>
      </Group>
      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs" verticalSpacing="xs">
        <Text size="sm" c="dimmed">
          File
        </Text>
        <Text size="sm" fw={600}>
          {current.display_name}
        </Text>
        <Text size="sm" c="dimmed">
          Source
        </Text>
        <Text size="sm" style={{ overflowWrap: "anywhere" }}>
          {current.source_path}
        </Text>
        <Text size="sm" c="dimmed">
          Size
        </Text>
        <Text size="sm">{formatBytes(current.size_bytes)}</Text>
        <Text size="sm" c="dimmed">
          Progress
        </Text>
        <Text size="sm">{formatProgress(current.progress)}</Text>
        <Text size="sm" c="dimmed">
          ETA
        </Text>
        <Text size="sm">{formatDuration(current.progress?.eta_seconds)}</Text>
      </SimpleGrid>
      <MantineProgress value={percent} mt="md" size="lg" radius="xl" />
    </Card>
  );
}

function QueueCard({ stats }: { stats: StatsResponseContract }) {
  return (
    <Card withBorder shadow="sm" radius="md" padding="lg">
      <Group gap="xs" mb="md">
        <Title order={3}>Queue</Title>
        <Badge variant="light">{stats.queue.length}</Badge>
      </Group>
      {stats.queue.length === 0 ? (
        <Text c="dimmed">Queue is empty.</Text>
      ) : (
        <List spacing="sm" listStyleType="none">
          {stats.queue.map((item) => (
            <List.Item
              key={item.source_path}
              style={{ borderTop: "1px solid var(--mantine-color-gray-2)", paddingTop: "0.5rem" }}
            >
              <Stack gap={2}>
                <Group justify="space-between" align="baseline">
                  <Text fw={600} size="sm">
                    {item.display_name}
                  </Text>
                  <Text size="sm" c="dimmed" style={{ whiteSpace: "nowrap" }}>
                    {formatBytes(item.size_bytes)}
                  </Text>
                </Group>
                <Text size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>
                  {item.source_path}
                </Text>
              </Stack>
            </List.Item>
          ))}
        </List>
      )}
    </Card>
  );
}

export default function App() {
  const [stats, setStats] = useState<StatsResponseContract | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    async function refreshStats() {
      try {
        const response = await api.api.getStats({ cache: "no-store" });
        if (!cancelled) {
          setStats(response.data);
          setError(null);
        }
      } catch (caught) {
        if (!cancelled) {
          setError(caught instanceof Error ? caught.message : "Request failed");
        }
      } finally {
        if (!cancelled) {
          timer = window.setTimeout(() => {
            void refreshStats();
          }, POLL_INTERVAL_MS);
        }
      }
    }

    void refreshStats();

    return () => {
      cancelled = true;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, []);

  return (
    <Container size="md" py="xl">
      <Stack gap="md">
        <Group justify="space-between" align="baseline">
          <Title order={1}>Optimizerr</Title>
          {error !== null ? (
            <Text size="sm" c="red">
              Failed to fetch stats: {error}
            </Text>
          ) : (
            <Text size="sm" c="dimmed">
              {stats === null
                ? "Connecting…"
                : `Updated ${new Date(stats.generated_at).toLocaleTimeString()}`}
            </Text>
          )}
        </Group>

        {error !== null && stats === null ? (
          <Alert color="red" title="Unable to load stats">
            {error}
          </Alert>
        ) : null}

        <CurrentJobCard current={stats?.current ?? null} />
        {stats !== null ? <QueueCard stats={stats} /> : null}
      </Stack>
    </Container>
  );
}
