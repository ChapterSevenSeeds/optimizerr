import React from "react";
import ReactDOM from "react-dom/client";
import { createTheme, MantineProvider } from "@mantine/core";
import { QueryClientProvider } from "@tanstack/react-query";
import "@mantine/core/styles.css";
import { createQueryClient } from "./api/client";
import App from "./App";

// Darker than the default, so buttons, badges and colored text stand out.
const theme = createTheme({ primaryShade: { light: 9, dark: 8 }, autoContrast: true });

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <MantineProvider theme={theme} defaultColorScheme="auto">
      <QueryClientProvider client={createQueryClient()}>
        <App />
      </QueryClientProvider>
    </MantineProvider>
  </React.StrictMode>,
);
