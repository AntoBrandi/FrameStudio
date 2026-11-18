import { QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { needsSetup } from "./gate";
import { firstImageModel, packReady, SetupWizard, stepsFor } from "./SetupWizard";

// M3.5: first-run setup. The gate, the steps a choice leads through, and Skip.

describe("setup gate", () => {
  it("leads every page to the wizard while setup is pending", () => {
    expect(needsSetup({ setup: "pending" }, "/")).toBe(true);
    expect(needsSetup({ setup: "pending" }, "/settings")).toBe(true);
    expect(needsSetup({ setup: "pending" }, "/setup")).toBe(false);
    expect(needsSetup({ setup: "skipped" }, "/")).toBe(false);
    expect(needsSetup({ setup: "done" }, "/image")).toBe(false);
    expect(needsSetup(undefined, "/")).toBe(false); // settings still loading: no flash of the wizard
  });
});

describe("setup steps", () => {
  it("skip models and downloads when hosted only, downloads when nothing is chosen", () => {
    expect(stepsFor("hybrid", 2)).toEqual(["welcome", "machine", "mode", "models", "connect", "download", "first"]);
    expect(stepsFor("local", 0)).toEqual(["welcome", "machine", "mode", "models", "connect", "first"]);
    expect(stepsFor("api_first", 3)).toEqual(["welcome", "machine", "mode", "connect", "first"]);
  });

  it("offers only packs whose models run on an engine FrameStudio has", () => {
    const pack = (engine: string | null) =>
      ({ models: [{ variant: { fit: { engine } } }] }) as unknown as Parameters<typeof packReady>[0];
    expect(packReady(pack("comfyui"))).toBe(true);
    expect(packReady(pack("llamacpp"))).toBe(true); // the Offline Director (M6.7)
    expect(packReady(pack("tensorrt"))).toBe(false);
    expect(packReady({ models: [] } as unknown as Parameters<typeof packReady>[0])).toBe(false);
  });
});

function Harness() {
  const root = createRootRoute();
  const setup = createRoute({ getParentRoute: () => root, path: "/setup", component: SetupWizard });
  const home = createRoute({ getParentRoute: () => root, path: "/", component: () => <p>home</p> });
  const router = createRouter({
    routeTree: root.addChildren([setup, home]),
    history: createMemoryHistory({ initialEntries: ["/setup"] }),
  });
  return (
    <QueryClientProvider client={makeQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}

describe("first image", () => {
  it("uses Auto's best real model, never the mock engine", () => {
    const option = (id: string, rank: number | null, patch = {}) => ({
      id,
      name: id,
      rank,
      available: true,
      misfit: null,
      test_double: false,
      ...patch,
    });
    const mock = option("mock", 900, { test_double: true });
    expect(firstImageModel([mock])).toBeNull(); // wait for downloads or a key
    const local = option("z-image-turbo", 10, { available: false });
    expect(firstImageModel([local, mock])).toBeNull();
    const nano = option("nano-banana-pro", 20);
    expect(firstImageModel([local, nano, mock])?.id).toBe("nano-banana-pro");
    expect(firstImageModel([{ ...local, available: true }, nano, mock])?.id).toBe("z-image-turbo");
    expect(firstImageModel([option("video-only", 5, { misfit: "does not make images" }), nano])?.id).toBe(
      "nano-banana-pro",
    );
  });
});

describe("setup wizard", () => {
  it("welcomes, explains what stays private, and can be skipped", async () => {
    mockApi({
      "GET /api/setup/recommendations": { mode: "hybrid", packs: [], providers: [], disk_free_gb: 100 },
      "PATCH /api/settings": { setup: "skipped" },
    });
    render(<Harness />);
    expect(await screen.findByText("Welcome to FrameStudio")).toBeInTheDocument();
    expect(screen.getByText(/Nothing goes out unless you connect a service/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("setup-skip"));
    await waitFor(() =>
      expect(requests.find((r) => r.method === "PATCH" && r.path === "/api/settings")?.body).toEqual({
        setup: "skipped",
      }),
    );
    expect(await screen.findByText("home")).toBeInTheDocument();
  });
});
