import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createRouter } from "@tanstack/react-router";
import { Toaster } from "@/components/ui/sonner";
import { routeTree } from "./routeTree.gen";
import { ThemeProvider } from "./lib/theme";
import { AuthProvider } from "./lib/auth";
import { EntitlementsProvider } from "./lib/entitlements";
import "./styles.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});

const router = createRouter({
  routeTree,
  context: { queryClient },
  defaultPreload: "intent",
  scrollRestoration: true,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}

function renderApp() {
  ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
      <QueryClientProvider client={queryClient}>
        <ThemeProvider>
          <AuthProvider>
            <EntitlementsProvider>
              <RouterProvider router={router} />
              <Toaster position="top-right" richColors />
            </EntitlementsProvider>
          </AuthProvider>
        </ThemeProvider>
      </QueryClientProvider>
    </React.StrictMode>,
  );
}

if (import.meta.env.DEV) {
  void import("./preview/boot").then(({ bootPreview }) => {
    bootPreview();
    renderApp();
  });
} else {
  renderApp();
}
