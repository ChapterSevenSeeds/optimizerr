import { Stack } from "@mantine/core";
import GeneralCard from "./settings/GeneralCard";
import LibrariesCard from "./settings/LibrariesCard";
import NotificationsCard from "./settings/NotificationsCard";

export default function SettingsPage() {
  return (
    <Stack>
      <LibrariesCard />
      <GeneralCard />
      <NotificationsCard />
    </Stack>
  );
}
