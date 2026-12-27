import { Alert, Container, Group, Image, Tabs, Title } from "@mantine/core";
import { useLiveUpdates } from "./api/live";
import DashboardPage from "./pages/DashboardPage";
import SettingsPage from "./pages/SettingsPage";
import WorkersPage from "./pages/WorkersPage";
import "./App.css";

export default function App() {
  const connection = useLiveUpdates();

  return (
    <Container size="xl" py="md">
      <Group gap="sm" mb="sm">
        <Image src="/logo.png" alt="" w={40} h={40} />
        <Title order={1}>Optimizerr</Title>
      </Group>
      {connection === "reconnecting" && (
        <Alert color="red" mb="sm">
          Lost the connection to the server. Reconnecting...
        </Alert>
      )}
      <Tabs defaultValue="dashboard" keepMounted={false}>
        <Tabs.List mb="md">
          <Tabs.Tab value="dashboard">Dashboard</Tabs.Tab>
          <Tabs.Tab value="workers">Workers</Tabs.Tab>
          <Tabs.Tab value="settings">Settings</Tabs.Tab>
        </Tabs.List>
        <Tabs.Panel value="dashboard">
          <DashboardPage />
        </Tabs.Panel>
        <Tabs.Panel value="workers">
          <WorkersPage />
        </Tabs.Panel>
        <Tabs.Panel value="settings">
          <SettingsPage />
        </Tabs.Panel>
      </Tabs>
    </Container>
  );
}
