import { useState } from "react";
import { Container, Group, Tabs, Title, Text } from "@mantine/core";
import DashboardPage from "./pages/DashboardPage";
import SettingsPage from "./pages/SettingsPage";
import WorkersPage from "./pages/WorkersPage";
import "./App.css";

type PageKey = "dashboard" | "workers" | "settings";

export default function App() {
  const [page, setPage] = useState<PageKey>("dashboard");
  return (
    <div className="app-shell">
      <Container size="xl" py="md">
        <Group justify="space-between" align="baseline" mb="sm">
          <Title order={1}>Optimizerr</Title>
          <Text size="sm" c="dimmed">
            Distributed media optimizer
          </Text>
        </Group>
        <Tabs
          value={page}
          keepMounted={false}
          onChange={(value) => setPage((value ?? "dashboard") as PageKey)}
        >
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
    </div>
  );
}
