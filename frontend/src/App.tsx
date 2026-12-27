import { Container, Tabs, Title } from "@mantine/core";
import DashboardPage from "./pages/DashboardPage";
import SettingsPage from "./pages/SettingsPage";
import WorkersPage from "./pages/WorkersPage";
import "./App.css";

export default function App() {
  return (
    <Container size="xl" py="md">
      <Title order={1} mb="sm">
        Optimizerr
      </Title>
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
