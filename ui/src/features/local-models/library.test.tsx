import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { Schemas } from "@/api/client";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { applyInstall, type LibraryModel, ModelLibrary } from "./ModelLibrary";

// M3.4: Settings › Models.

type InstallOut = Schemas["InstallOut"];

function variant(id: string, rating: Schemas["Fit"]["rating"] = "fits"): LibraryModel["variant"] {
  return {
    variant_id: id,
    label: id.toUpperCase(),
    fit: { rating, engine: "comfyui", on_cpu: false, reason: "Fits in GPU memory." },
    bytes: 9_820_000_000,
    curated: id === "q4",
  };
}

function model(id: string, commercial: "yes" | "no", installs: Record<string, InstallOut> = {}): LibraryModel {
  return {
    model_id: id,
    name: id === "free" ? "Free model" : "Restricted model",
    kind: "image",
    use: "Stills",
    license_id: commercial === "yes" ? "apache-2.0" : "flux-dev-non-commercial",
    license: {
      name: commercial === "yes" ? "Apache 2.0" : "FLUX [dev] Non-Commercial License",
      commercial,
      accept: commercial !== "yes",
      notes: commercial === "yes" ? null : "Outputs may be used commercially, the model may not.",
      url: "https://example.com/license",
    },
    variant: variant("q4"),
    variants: [variant("q4"), variant("bf16", "wont_fit")],
    installs,
    license_accepted: commercial === "yes",
  };
}

function install(patch: Partial<InstallOut>): InstallOut {
  return {
    id: "i1",
    model_id: "free",
    variant_id: "q4",
    status: "downloading",
    bytes_total: 9_820_000_000,
    bytes_done: 2_000_000_000,
    error_code: null,
    error_message: null,
    job_id: "j1",
    installed_at: null,
    verified_at: null,
    ...patch,
  };
}

function Harness() {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <ModelLibrary />
    </QueryClientProvider>
  );
}

const row = (id: string) => document.querySelector(`[data-variant="${id}"]`) as HTMLElement;

describe("model library", () => {
  it("shows variants with their fit, progress and actions", async () => {
    mockApi({
      "GET /api/local-models": [model("free", "yes", { q4: install({}) }), model("pro", "no")],
      "POST /api/local-models/installs/i1/pause": install({ status: "paused" }),
    });
    const user = userEvent.setup();
    render(<Harness />);
    await screen.findAllByTestId("library-model");
    const downloading = row("free/q4");
    expect(downloading).toHaveAttribute("data-status", "downloading");
    expect(downloading).toHaveTextContent("Downloading · 2.0 GB / 9.8 GB");
    expect(downloading).toHaveTextContent("Suggested here");
    expect(row("free/bf16")).toHaveTextContent("Won't fit");
    await user.click(within(downloading).getByTestId("model-pause"));
    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path === "/api/local-models/installs/i1/pause")).toBe(true),
    );
  });

  it("asks for the license before downloading, and filters for commercial use", async () => {
    mockApi({
      "GET /api/local-models": [model("free", "yes"), model("pro", "no")],
      "POST /api/local-models/pro/variants/q4/install": new Response(JSON.stringify(install({ model_id: "pro" })), {
        status: 202,
      }),
    });
    const user = userEvent.setup();
    render(<Harness />);
    await screen.findAllByTestId("library-model");
    await user.click(within(row("pro/q4")).getByTestId("model-download"));
    const dialog = screen.getByTestId("license-dialog");
    expect(dialog).toHaveTextContent("Accept the FLUX [dev] Non-Commercial License to download this model");
    expect(dialog).toHaveTextContent("Outputs may be used commercially");
    await user.click(within(dialog).getByTestId("accept-license"));
    await waitFor(() =>
      expect(requests.find((r) => r.path === "/api/local-models/pro/variants/q4/install")?.body).toEqual({
        accept_license: true,
      }),
    );
    await user.click(screen.getByTestId("commercial-only"));
    expect(screen.getAllByTestId("library-model")).toHaveLength(1);
  });

  it("applies install events to the cached list", () => {
    const before = [model("free", "yes"), model("pro", "no")];
    const after = applyInstall(before, install({ status: "installed", bytes_done: 9_820_000_000 }));
    expect(after?.[0]?.installs.q4?.status).toBe("installed");
    expect(after?.[1]).toBe(before[1]);
  });
});
