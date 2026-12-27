import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Progress,
  SimpleGrid,
  Stack,
  Text,
  Title,
} from "@mantine/core";
import { api, type JobContract, type WorkerContract } from "../api/client";
import { getErrorMessage } from "../errors";
import { formatBytes, formatDateTime, formatDuration, formatLimit, formatProgress } from "../format";

const ACTIVE_STATES = new Set<string>(["uploading", "transcoding", "downloading"]);

const STATE_LABELS: Record<JobContract["state"], string> = {
  pending: "Pending",
  blocked: "Blocked",
  skipped: "Skipped",
  cancelled: "Cancelled",
  queued: "Queued",
  uploading: "Uploading to worker",
  transcoding: "Transcoding",
  downloading: "Downloading result",
  finished: "Finished",
  failed: "Failed",
};

const STATE_COLORS: Record<JobContract["state"], string> = {
  pending: "gray",
  blocked: "orange",
  skipped: "gray",
  cancelled: "gray",
  queued: "gray",
  uploading: "blue",
  transcoding: "grape",
  downloading: "teal",
  finished: "green",
  failed: "red",
};

export function StateBadge({ state }: { state: JobContract["state"] }) {
  return (
    <Badge variant="light" color={STATE_COLORS[state]}>
      {STATE_LABELS[state]}
    </Badge>
  );
}

function ActiveJobCard({ job }: { job: JobContract }) {
  const percent = job.progress?.percent ?? 0;
  return (
    <Card withBorder shadow="sm" radius="md" padding="md" data-testid={`active-job-${job.id}`}>
      <Group justify="space-between" mb="xs" align="flex-start">
        <Text fw={600} style={{ overflowWrap: "anywhere" }} aria-label={`Active job ${job.display_name}`}>
          {job.display_name}
        </Text>
        <StateBadge state={job.state} />
      </Group>
      <Stack gap={4}>
        <Text size="xs" c="dimmed" className="mono">
          {job.source_path}
        </Text>
        <Text size="sm">Worker: {job.worker_name ?? "—"}</Text>
        <Text size="sm">{formatProgress(job.progress)}</Text>
        <Text size="sm" c="dimmed">
          ETA: {formatDuration(job.progress?.eta_seconds)} · Try {job.processing_tries}
        </Text>
        <Progress value={percent} mt="xs" size="lg" radius="xl" />
      </Stack>
    </Card>
  );
}

function JobListItem({ job, onRetry, retrying }: { job: JobContract; onRetry: (id: number) => void; retrying: boolean }) {
  return (
    <Card withBorder radius="sm" padding="xs" mb="xs">
      <Stack gap={4}>
        <Group justify="space-between" align="baseline">
          <Text fw={600} size="sm" style={{ overflowWrap: "anywhere" }}>
            {job.display_name}
          </Text>
          <StateBadge state={job.state} />
        </Group>
        <Text size="xs" c="dimmed" className="mono">
          {job.source_path}
        </Text>
        <Group justify="space-between">
          <Text size="xs" c="dimmed">
            Worker: {job.worker_name ?? "—"} · Tries: {job.processing_tries}
          </Text>
          {job.state === "failed" ? (
            <Button size="xs" variant="light" onClick={() => onRetry(job.id)} loading={retrying}>
              Retry
            </Button>
          ) : null}
        </Group>
        {job.error_string ? (
          <Text
            size="xs"
            c={job.state === "failed" || job.state === "blocked" ? "red" : "orange"}
            style={{ overflowWrap: "anywhere" }}
          >
            {job.error_string}
          </Text>
        ) : null}
      </Stack>
    </Card>
  );
}

function JobColumn({
  title,
  jobs,
  emptyText,
  total,
  truncatedText,
  onRetry,
  retryingId,
}: {
  title: string;
  jobs: JobContract[];
  emptyText: string;
  total?: number;
  truncatedText?: string;
  onRetry?: (id: number) => void;
  retryingId?: number | null;
}) {
  return (
    <Card
      withBorder
      shadow="sm"
      radius="md"
      padding="md"
      style={{ display: "flex", flexDirection: "column", minHeight: 0 }}
      data-testid={`job-column-${title.toLowerCase()}`}
    >
      <Group gap="xs" mb="sm">
        <Title order={3} size="h4">
          {title}
        </Title>
        <Badge variant="light">{total ?? jobs.length}</Badge>
      </Group>
      <div className="list-scroll" style={{ flex: 1 }}>
        {jobs.length === 0 ? (
          <Text c="dimmed" size="sm">
            {emptyText}
          </Text>
        ) : (
          <>
            {total !== undefined && total > jobs.length ? (
              <Text size="xs" c="dimmed" mb="xs">
                {truncatedText ?? `Showing the ${jobs.length} most recent of ${total}.`}
              </Text>
            ) : null}
            {jobs.map((job) => (
              <JobListItem
                key={job.id}
                job={job}
                onRetry={onRetry ?? (() => undefined)}
                retrying={retryingId === job.id}
              />
            ))}
          </>
        )}
      </div>
    </Card>
  );
}

function WorkerSummary({ worker }: { worker: WorkerContract }) {
  return (
    <Card withBorder radius="sm" padding="xs">
      <Group justify="space-between" mb={4}>
        <Text fw={600} size="sm">
          {worker.name}
        </Text>
        <Group gap={4}>
          {!worker.enabled ? (
            <Badge size="xs" variant="light" color="gray">
              Disabled
            </Badge>
          ) : null}
          <Badge size="xs" variant="light" color={worker.online ? "green" : "red"}>
            {worker.online ? "Online" : "Offline"}
          </Badge>
        </Group>
      </Group>
      <Text size="xs" c="dimmed" className="mono">
        {worker.url}
      </Text>
      <Text size="xs" c="dimmed">
        Free disk: {formatBytes(worker.free_disk_bytes)} · Current job:{" "}
        {worker.current_job_id !== null ? `#${worker.current_job_id}` : "idle"}
      </Text>
      {worker.last_error ? (
        <Text size="xs" c="red" style={{ overflowWrap: "anywhere" }}>
          {worker.last_error}
        </Text>
      ) : null}
    </Card>
  );
}

export default function DashboardPage() {
  const queryClient = useQueryClient();
  const statsQuery = useQuery({
    queryKey: ["stats"],
    queryFn: async () => (await api.api.getStats({ cache: "no-store" })).data,
    refetchInterval: 2000,
  });

  const librariesQuery = useQuery({
    queryKey: ["libraries"],
    queryFn: async () => (await api.api.listLibraries({ cache: "no-store" })).data,
    refetchInterval: 5000,
  });
  const outputQuery = useQuery({
    queryKey: ["output-directory"],
    queryFn: async () => (await api.api.getOutputDirectory({ cache: "no-store" })).data,
    refetchInterval: 5000,
  });

  const retryMutation = useMutation({
    mutationFn: async (jobId: number) => {
      await api.api.retryJob(jobId);
    },
    onSettled: async () => {
      await queryClient.invalidateQueries({ queryKey: ["stats"] });
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["stats"] });
    },
  });

  const stats = statsQuery.data;
  if (statsQuery.isError && !stats) {
    return (
      <Alert color="red" title="Unable to load stats">
        {getErrorMessage(statsQuery.error)}
      </Alert>
    );
  }
  if (!stats) {
    return <Text c="dimmed">Connecting…</Text>;
  }

  const libraries = librariesQuery.data;
  const outputDir = outputQuery.data;
  const setupIssues: string[] = [];
  if (libraries !== undefined && libraries.length === 0) {
    setupIssues.push("No libraries are configured. Add one on the Settings tab.");
  }
  if (outputDir !== undefined && !outputDir.configured) {
    setupIssues.push("No output directory is configured. Set one on the Settings tab.");
  }
  const unavailableLibraries = (libraries ?? []).filter((library) => !library.available);
  if (unavailableLibraries.length > 0) {
    setupIssues.push(
      `Unavailable libraries: ${unavailableLibraries.map((library) => library.name).join(", ")}.`,
    );
  }
  if (outputDir?.configured && !outputDir.available) {
    setupIssues.push(`Output directory is unavailable: ${outputDir.path ?? ""}`);
  }

  const activeJobs = stats.jobs.filter((job) => ACTIVE_STATES.has(job.state));
  // Pending jobs are settling or waiting for their probe; show them as queued.
  const queuedJobs = stats.jobs.filter((job) => job.state === "queued" || job.state === "pending");
  const finishedJobs = stats.jobs.filter((job) => job.state === "finished");
  // Blocked jobs are not failures, but the user needs to see why they wait.
  const failedJobs = stats.jobs.filter((job) => job.state === "failed" || job.state === "blocked");

  return (
    <Stack gap="md">
      <Group justify="space-between" align="baseline">
        <Group gap="sm" align="baseline">
          <Title order={2}>Dashboard</Title>
          <Badge variant="light" color="blue" data-testid="transfer-limit-badge">
            Transfer limit: {formatLimit(stats.transfer_limit_kbps)}
          </Badge>
        </Group>
        <Text size="sm" c="dimmed">
          Updated {formatDateTime(stats.generated_at)}
        </Text>
      </Group>
      {statsQuery.isError ? (
        <Alert color="red" title="Stats refresh failed">
          {getErrorMessage(statsQuery.error)}
        </Alert>
      ) : null}
      {retryMutation.isError ? (
        <Alert color="red" title="Retry failed">
          {getErrorMessage(retryMutation.error)}
        </Alert>
      ) : null}
      {setupIssues.length > 0 ? (
        <Alert color="orange" title="Setup needed" data-testid="setup-banner">
          {setupIssues.map((issue) => (
            <Text key={issue} size="sm">
              {issue}
            </Text>
          ))}
        </Alert>
      ) : null}

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="sm">
          Active jobs
        </Title>
        {activeJobs.length === 0 ? (
          <Text c="dimmed" size="sm">
            No job is currently processing.
          </Text>
        ) : (
          <div className="job-grid">
            {activeJobs.map((job) => (
              <ActiveJobCard key={job.id} job={job} />
            ))}
          </div>
        )}
      </Card>

      <Card withBorder shadow="sm" radius="md" padding="md">
        <Title order={3} size="h4" mb="sm">
          Workers
        </Title>
        {stats.workers.length === 0 ? (
          <Text c="dimmed" size="sm">
            No workers configured. Add one on the Workers tab.
          </Text>
        ) : (
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="xs">
            {stats.workers.map((worker) => (
              <WorkerSummary key={worker.id} worker={worker} />
            ))}
          </SimpleGrid>
        )}
      </Card>

      <SimpleGrid cols={{ base: 1, lg: 3 }} spacing="md">
        <JobColumn
          title="Queued"
          jobs={queuedJobs}
          total={stats.total_queued_jobs ?? queuedJobs.length}
          truncatedText={`Showing the next ${queuedJobs.length} of ${stats.total_queued_jobs ?? queuedJobs.length}.`}
          emptyText="Queue is empty."
        />
        <JobColumn
          title="Finished"
          jobs={finishedJobs}
          total={stats.total_finished_jobs}
          emptyText="No finished jobs."
        />
        <JobColumn
          title="Errored"
          jobs={failedJobs}
          total={stats.total_errored_jobs ?? failedJobs.length}
          truncatedText={`Showing ${failedJobs.length} of ${stats.total_errored_jobs ?? failedJobs.length}.`}
          emptyText="No errored jobs."
          onRetry={(id) => retryMutation.mutate(id)}
          retryingId={retryMutation.isPending ? retryMutation.variables : null}
        />
      </SimpleGrid>
    </Stack>
  );
}
