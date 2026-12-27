import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, Card, Group, NumberInput, Stack, Switch, Text, Title } from "@mantine/core";
import { api, type SettingsInput } from "../../api/client";
import ErrorAlert from "../../components/ErrorAlert";

export default function GeneralCard() {
  // Only what the user changed, so everything else shows the saved value.
  const [edited, setEdited] = useState<Partial<SettingsInput>>({});
  const settings = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.getSettings()).data,
  });
  const save = useMutation({
    mutationFn: (input: SettingsInput) => api.updateSettings(input),
    onSuccess: () => setEdited({}),
  });

  function edit(change: Partial<SettingsInput>) {
    save.reset();
    setEdited({ ...edited, ...change });
  }

  if (!settings.data) {
    return <ErrorAlert error={settings.error} />;
  }
  const { transfer_limit_kbps, scan_interval_seconds, settle_seconds, start_workers_automatically } = {
    ...settings.data,
    ...edited,
  };
  const input = { transfer_limit_kbps, scan_interval_seconds, settle_seconds, start_workers_automatically };

  return (
    <Card withBorder>
      <Stack gap="md" maw={520}>
        <Title order={3} size="h4">
          General
        </Title>
        <NumberInput
          label="Transfer limit (KiB/s)"
          description="Shared by all uploads and downloads between the server and its workers. 0 means unlimited."
          min={0}
          allowDecimal={false}
          value={transfer_limit_kbps}
          onChange={(value) => edit({ transfer_limit_kbps: Number(value) })}
        />
        <NumberInput
          label="Scan interval (seconds)"
          description="Time between library scans."
          min={1}
          value={scan_interval_seconds}
          onChange={(value) => edit({ scan_interval_seconds: Number(value) })}
        />
        <NumberInput
          label="Settle time (seconds)"
          description="How long a new or changed file has to stay the same before it is used."
          min={0}
          value={settle_seconds}
          onChange={(value) => edit({ settle_seconds: Number(value) })}
        />
        <Switch
          label="Start workers automatically"
          description="When off, workers get no files after a server start until you press Start workers on the dashboard."
          checked={start_workers_automatically}
          onChange={(event) => edit({ start_workers_automatically: event.currentTarget.checked })}
        />
        <Group>
          <Button onClick={() => save.mutate(input)} loading={save.isPending}>
            Save settings
          </Button>
          {save.isSuccess && (
            <Text size="sm" c="green">
              Saved
            </Text>
          )}
        </Group>
        <ErrorAlert error={save.error} />
      </Stack>
    </Card>
  );
}
