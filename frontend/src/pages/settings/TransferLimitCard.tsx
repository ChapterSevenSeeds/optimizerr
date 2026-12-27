import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, Card, Group, NumberInput, Stack, Text, Title } from "@mantine/core";
import { api } from "../../api/client";
import ErrorAlert from "../../components/ErrorAlert";

export default function TransferLimitCard() {
  // null until the user changes it, so the saved limit is shown.
  const [edited, setEdited] = useState<number | null>(null);
  const settings = useQuery({
    queryKey: ["settings"],
    queryFn: async () => (await api.getSettings()).data,
  });
  const limit = edited ?? settings.data?.transfer_limit_kbps ?? 0;
  const save = useMutation({
    mutationFn: () => api.updateSettings({ transfer_limit_kbps: limit }),
  });

  return (
    <Card withBorder>
      <Stack gap="sm">
        <div>
          <Title order={3} size="h4">
            Transfer limit
          </Title>
          <Text size="sm" c="dimmed">
            Shared by all uploads and downloads between the server and its workers. 0 means unlimited.
          </Text>
        </div>
        <Group align="flex-end">
          <NumberInput
            label="Transfer limit (KiB/s)"
            min={0}
            allowDecimal={false}
            value={limit}
            onChange={(value) => setEdited(Number(value))}
          />
          <Button onClick={() => save.mutate()} loading={save.isPending}>
            Save limit
          </Button>
          {save.isSuccess && edited === settings.data?.transfer_limit_kbps && (
            <Text size="sm" c="green">
              Saved
            </Text>
          )}
        </Group>
        <ErrorAlert error={settings.error ?? save.error} />
      </Stack>
    </Card>
  );
}
