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
import { api, type JobContract, type StatsResponseContract } from "./api/client";
import { formatBytes, formatDuration, formatProgress } from "./format";

const POLL_INTERVAL_MS = 1000;

const ACTIVE_STATES = new Set<string>([
  "starting",
  "copy_local",
  "ffmpeg",
  "copy_remote",
]);

const STATE_LABELS: Record<string, string> = {
  queued: "Queued",
  starting: "Starting",
  copy_local: "Copying to local storage",
  ffmpeg: "Transcoding (ffmpeg)",
  copy_remote: "Publishing to output",
  finished: "Finished",
  failed: "Failed",
};

function CurrentJobCard({ current }: { current: JobContract | null }) {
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

  const progress = "progress" in current ? current.progress : null;
  const percent = progress?.percent ?? 0;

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
        <Text size="sm">{formatProgress(progress)}</Text>
        <Text size="sm" c="dimmed">
          ETA
        </Text>
        <Text size="sm">{formatDuration(progress?.eta_seconds)}</Text>
      </SimpleGrid>
      <MantineProgress value={percent} mt="md" size="lg" radius="xl" />
    </Card>
  );
}

function JobsCard({ jobs }: { jobs: JobContract[] }) {
  return (
    <Card withBorder shadow="sm" radius="md" padding="lg">
      <Group gap="xs" mb="md">
        <Title order={3}>Jobs</Title>
        <Badge variant="light">{jobs.length}</Badge>
      </Group>
      {jobs.length === 0 ? (
        <Text c="dimmed">No other jobs.</Text>
      ) : (
        <List spacing="sm" listStyleType="none">
          {jobs.map((job) => (
            <List.Item
              key={job.source_path}
              style={{ borderTop: "1px solid var(--mantine-color-gray-2)", paddingTop: "0.5rem" }}
            >
              <Stack gap={2}>
                <Group justify="space-between" align="baseline">
                  <Text fw={600} size="sm">
                    {job.display_name}
                  </Text>
                  <Group gap="xs">
                    <Badge variant="light" color={job.state === "failed" ? "red" : undefined}>
                      {STATE_LABELS[job.state] ?? job.state}
                    </Badge>
                    <Text size="sm" c="dimmed" style={{ whiteSpace: "nowrap" }}>
                      {formatBytes(job.size_bytes)}
                    </Text>
                  </Group>
                </Group>
                <Text size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>
                  {job.source_path}
                </Text>
                {job.state === "failed" ? (
                  <Text size="xs" c="red">
                    {job.error_string}
                  </Text>
                ) : null}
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

  const current = stats?.jobs.find((job) => ACTIVE_STATES.has(job.state)) ?? null;
  const otherJobs = stats?.jobs.filter((job) => job !== current) ?? [];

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

        <CurrentJobCard current={current} />
        {stats !== null ? <JobsCard jobs={otherJobs} /> : null}
      </Stack>
    </Container>
  );
}
