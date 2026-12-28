import { useState } from "react";
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Menu,
  Pagination,
  Progress,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { api, type MediaFileInfo, type WorkerInfo } from "../api/client";
import ErrorAlert from "../components/ErrorAlert";
import WorkerStatus from "../components/WorkerStatus";
import { fileName, folderName, formatBytes, formatDuration, formatTime } from "../format";

export default function DashboardPage() {
  const workers = useQuery({
    queryKey: ["workers"],
    queryFn: async () => (await api.listWorkers()).data,
  });

  return (
    <Stack>
      <SetupProblems hasNoWorkers={workers.data?.length === 0} />
      <WorkersNotStarted />
      <ErrorAlert error={workers.error} />
      <div className="worker-grid">
        {workers.data?.map((worker) => <WorkerCard key={worker.id} worker={worker} />)}
      </div>
      <SimpleGrid cols={{ base: 1, lg: 3 }}>
        <FileColumn title="Queued" status="queued" actions={QUEUE_ACTIONS} />
        <FileColumn title="Finished" status="finished" actions={REQUEUE_ACTIONS} />
        <FileColumn title="Errored" status="errored" actions={REQUEUE_ACTIONS} />
      </SimpleGrid>
    </Stack>
  );
}

function SetupProblems({ hasNoWorkers }: { hasNoWorkers: boolean }) {
  const settings = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.getSettings()).data,
  });
  const libraries = useQuery({
    queryKey: ["libraries"],
    queryFn: async () => (await api.listLibraries()).data,
  });

  const problems: string[] = [];
  if (hasNoWorkers) {
    problems.push("No workers yet. Add one on the Workers tab.");
  }
  if (libraries.data?.length === 0) {
    problems.push("No libraries yet. Add one on the Settings tab.");
  }
  for (const library of libraries.data ?? []) {
    if (!library.available) {
      problems.push(`Library ${library.name} is missing or empty: ${library.path}`);
    }
  }
  if (settings.data && !settings.data.output_dir_available) {
    problems.push(`The output directory is missing: ${settings.data.output_dir}`);
  }
  if (problems.length === 0) {
    return null;
  }
  return (
    <Alert color="orange" title="Setup needed">
      {problems.map((problem) => (
        <Text key={problem} size="sm">
          {problem}
        </Text>
      ))}
    </Alert>
  );
}

function WorkersNotStarted() {
  const settings = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.getSettings()).data,
  });
  const start = useMutation({ mutationFn: () => api.startWorkers() });

  if (settings.data?.workers_started !== false) {
    return null;
  }
  return (
    <Alert title="Workers are not started">
      <Stack gap="sm" align="flex-start">
        <Text size="sm">They get no files until you start them.</Text>
        <Button size="xs" onClick={() => start.mutate()} loading={start.isPending}>
          Start workers
        </Button>
        <ErrorAlert error={start.error} />
      </Stack>
    </Alert>
  );
}

function WorkerCard({ worker }: { worker: WorkerInfo }) {
  const { job } = worker;
  return (
    <Card withBorder data-testid={`worker-${worker.id}`}>
      <WorkerStatus worker={worker} />
      {job ? (
        <Stack gap={4} mt="sm">
          <Text fw={600} size="sm" title={job.path}>
            {fileName(job.path)}
          </Text>
          <Text size="sm">
            {formatBytes(job.size_bytes)} · {job.step} · {Math.floor(job.progress * 100)}%
            {job.eta_seconds !== null && ` · ${formatDuration(job.eta_seconds)} left`}
          </Text>
          <Progress value={job.progress * 100} size="lg" />
        </Stack>
      ) : (
        <Text size="sm" mt="sm">
          Idle
        </Text>
      )}
    </Card>
  );
}

interface FileAction {
  label: string;
  run: (fileId: number) => Promise<unknown>;
}

const QUEUE_ACTIONS: FileAction[] = [
  { label: "Move up one", run: (fileId) => api.moveFile(fileId, { to: "up" }) },
  { label: "Move down one", run: (fileId) => api.moveFile(fileId, { to: "down" }) },
  { label: "Move to top", run: (fileId) => api.moveFile(fileId, { to: "top" }) },
  { label: "Move to bottom", run: (fileId) => api.moveFile(fileId, { to: "bottom" }) },
  { label: "Mark as finished", run: (fileId) => api.finishFile(fileId) },
];

const REQUEUE_ACTIONS: FileAction[] = [
  { label: "Requeue at the top", run: (fileId) => api.requeueFile(fileId, { to: "top" }) },
  { label: "Requeue at the bottom", run: (fileId) => api.requeueFile(fileId, { to: "bottom" }) },
];

interface FileColumnProps {
  title: string;
  status: "queued" | "finished" | "errored";
  actions: FileAction[];
}

function FileColumn({ title, status, actions }: FileColumnProps) {
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const files = useQuery({
    queryKey: ["files", status, search, page],
    queryFn: async () => (await api.listFiles({ status, search, page })).data,
    placeholderData: keepPreviousData,
  });
  const runAction = useMutation({
    mutationFn: ({ fileId, action }: { fileId: number; action: FileAction }) => action.run(fileId),
  });

  const { files: shown, total, pages } = files.data ?? { files: [], total: 0, pages: page };
  // Files that left the list can take its last page with them.
  if (page > Math.max(1, pages)) {
    setPage(Math.max(1, pages));
  }

  return (
    <Card withBorder data-testid={`column-${status}`}>
      <Group gap="xs" mb="sm">
        <Title order={3} size="h4">
          {title}
        </Title>
        <Badge>{total.toLocaleString()}</Badge>
      </Group>
      <TextInput
        aria-label={`Filter ${title.toLowerCase()} files`}
        placeholder="Filter by name or folder"
        value={search}
        onChange={(event) => {
          setSearch(event.currentTarget.value);
          setPage(1);
        }}
        mb="sm"
      />
      <ErrorAlert error={files.error ?? runAction.error} />
      <Stack key={page} gap="xs" className="file-list">
        {shown.map((file) => (
          <FileRow key={file.id} file={file} timeLabel={`${title} at`}>
            <Menu position="bottom-end">
              <Menu.Target>
                <ActionIcon
                  variant="subtle"
                  color="gray"
                  size="sm"
                  aria-label={`Actions for ${fileName(file.path)}`}
                  disabled={runAction.isPending && runAction.variables?.fileId === file.id}
                >
                  ⋮
                </ActionIcon>
              </Menu.Target>
              <Menu.Dropdown>
                {actions.map((action) => (
                  <Menu.Item
                    key={action.label}
                    onClick={() => runAction.mutate({ fileId: file.id, action })}
                  >
                    {action.label}
                  </Menu.Item>
                ))}
              </Menu.Dropdown>
            </Menu>
          </FileRow>
        ))}
      </Stack>
      {pages > 1 && (
        <Pagination
          size="sm"
          mt="sm"
          total={pages}
          value={page}
          onChange={setPage}
          getControlProps={(control) => ({ "aria-label": `${control} page` })}
        />
      )}
    </Card>
  );
}

interface FileRowProps {
  file: MediaFileInfo;
  timeLabel: string;
  children: React.ReactNode;
}

function FileRow({ file, timeLabel, children }: FileRowProps) {
  return (
    <Card withBorder padding="xs" style={{ flexShrink: 0 }}>
      <Group justify="space-between" wrap="nowrap">
        <div>
          <Text fw={600} size="sm" title={file.path}>
            {fileName(file.path)}
          </Text>
          <Text size="xs" c="dimmed" className="path">
            {folderName(file.path)}
          </Text>
          <Text size="xs" c="dimmed">
            {timeLabel}: {formatTime(file.updated_at)}
            {file.processing_seconds !== null && ` · Took ${formatDuration(file.processing_seconds)}`}
          </Text>
        </div>
        <Stack gap={4} align="flex-end" style={{ flexShrink: 0 }}>
          <Text size="xs">{formatBytes(file.size_bytes)}</Text>
          {children}
        </Stack>
      </Group>
      {file.error && (
        <Text size="xs" c="red" style={{ overflowWrap: "anywhere" }}>
          {file.error}
        </Text>
      )}
    </Card>
  );
}
