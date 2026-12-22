import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "./styles.css";
import { ThemeRoot } from "./theme";
import { ZoneRoot } from "./time";

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } });

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ThemeRoot>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <ZoneRoot><App /></ZoneRoot>
        </BrowserRouter>
      </QueryClientProvider>
    </ThemeRoot>
  </React.StrictMode>,
);
