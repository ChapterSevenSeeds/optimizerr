import { Stack } from "@mantine/core";
import LibrariesCard from "./settings/LibrariesCard";
import NotificationsCard from "./settings/NotificationsCard";
import TransferLimitCard from "./settings/TransferLimitCard";

export default function SettingsPage() {
  return (
    <Stack>
      <LibrariesCard />
      <TransferLimitCard />
      <NotificationsCard />
    </Stack>
  );
}
