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
import "./App.css";
import { formatBytes, formatDuration, formatProgress } from "./format";

const POLL_INTERVAL_MS = 1000;

const ACTIVE_STATES = new Set<string>([
  "starting",
  "copy_local",
  "ffmpeg",
  "copy_remote",
]);

const STATE_LABELS: Record<JobContract["state"], string> = {
  queued: "Queued",
  starting: "Starting",
  copy_local: "Copying to local storage",
  ffmpeg: "Transcoding (ffmpeg)",
  copy_remote: "Publishing to output",
  finished: "Finished",
  failed: "Failed",
};

const STATE_COLORS: Record<JobContract["state"], string> = {
  queued: "gray",
  starting: "indigo",
  copy_local: "blue",
  ffmpeg: "grape",
  copy_remote: "teal",
  finished: "green",
  failed: "red",
};

function StateBadge({ state }: { state: JobContract["state"] }) {
  return (
    <Badge variant="light" color={STATE_COLORS[state]}>
      {STATE_LABELS[state]}
    </Badge>
  );
}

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
        <StateBadge state={current.state} />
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

function JobListItem({ job }: { job: JobContract }) {
  return (
    <List.Item style={{ borderTop: "1px solid var(--mantine-color-gray-2)", paddingTop: "0.5rem" }}>
      <Stack gap={2}>
        <Group justify="space-between" align="baseline">
          <Text fw={600} size="sm">
            {job.display_name}
          </Text>
          <Group gap="xs">
            <StateBadge state={job.state} />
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
  );
}

function JobSection({
  title,
  jobs,
  emptyText,
}: {
  title: string;
  jobs: JobContract[];
  emptyText: string;
}) {
  return (
    <Card
      withBorder
      shadow="sm"
      radius="md"
      padding="md"
      style={{ display: "flex", flexDirection: "column", minHeight: 0, overflow: "hidden" }}
    >
      <Group gap="xs" mb="sm" style={{ flexShrink: 0 }}>
        <Title order={3} size="h4">
          {title}
        </Title>
        <Badge variant="light">{jobs.length}</Badge>
      </Group>
      <div style={{ flex: 1, minHeight: 0, overflowY: "auto", paddingRight: "0.25rem" }}>
        {jobs.length === 0 ? (
          <Text c="dimmed" size="sm">
            {emptyText}
          </Text>
        ) : (
          <List spacing="sm" listStyleType="none">
            {jobs.map((job) => (
              <JobListItem key={job.source_path} job={job} />
            ))}
          </List>
        )}
      </div>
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
  const queuedJobs = stats?.jobs.filter((job) => job.state === "queued") ?? [];
  const finishedJobs = stats?.jobs.filter((job) => job.state === "finished") ?? [];
  const failedJobs = stats?.jobs.filter((job) => job.state === "failed") ?? [];

  return (
    <Container
      size="md"
      py="md"
      style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}
    >
      <Stack gap="md" style={{ flex: 1, minHeight: 0 }}>
        <Group justify="space-between" align="baseline" style={{ flexShrink: 0 }}>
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
          <Alert color="red" title="Unable to load stats" style={{ flexShrink: 0 }}>
            {error}
          </Alert>
        ) : null}

        <div style={{ flexShrink: 0 }}>
          <CurrentJobCard current={current} />
        </div>

        {stats !== null ? (
          <div className="job-sections">
            <JobSection title="Queued" jobs={queuedJobs} emptyText="Queue is empty." />
            <JobSection title="Finished" jobs={finishedJobs} emptyText="No finished jobs." />
            <JobSection title="Errored" jobs={failedJobs} emptyText="No errored jobs." />
          </div>
        ) : null}
      </Stack>
    </Container>
  );
}
