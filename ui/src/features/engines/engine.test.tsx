import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { applyEngine, type EngineOut, LocalEngines } from "./LocalEngine";

// M3.3: Settings › Machine › Local engine: install with its size, start and
// stop, free memory, and whether Dynamic VRAM came up.

function engine(patch: Partial<EngineOut> = {}): EngineOut {
  return {
    id: "comfyui",
    name: "ComfyUI",
    status: "missing",
    version: null,
    dynamic_vram: null,
    flags: ["--vram-headroom", "0.5", "--fast", "fp8_matrix_mult"],
    message: null,
    loaded: null,
    runs: 0,
    loads: 0,
    install_bytes: 8 * 1024 ** 3,
    install_job_id: null,
    plan: "ComfyUI v0.45.0 · PyTorch 2.14.1 for CUDA 13.0",
    plan_note: null,
    installable: true,
    outdated: false,
    ...patch,
  };
}

function Harness() {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <LocalEngines />
    </QueryClientProvider>
  );
}

describe("local engine", () => {
  it("asks before installing and says how much it downloads", async () => {
    let current = engine();
    mockApi({
      "GET /api/engines": () => [current],
      "GET /api/jobs": [],
      "POST /api/engines/comfyui/install": () => {
        current = engine({ status: "installing", install_job_id: "job1" });
        return current;
      },
    });
    render(<Harness />);
    const card = await screen.findByTestId("engine-comfyui");
    expect(card).toHaveTextContent("Would install ComfyUI v0.45.0 · PyTorch 2.14.1 for CUDA 13.0 · about 8.6 GB");
    expect(card).toHaveTextContent("--vram-headroom 0.5 --fast fp8_matrix_mult");
    await userEvent.click(screen.getByTestId("engine-install"));
    expect(screen.getByTestId("engine-confirm")).toHaveTextContent("about 8.6 GB in all");
    expect(requests.some((r) => r.path.endsWith("/install"))).toBe(false);
    await userEvent.click(screen.getByTestId("engine-install-confirm"));
    await waitFor(() => expect(screen.getByTestId("engine-status")).toHaveAttribute("data-status", "installing"));
    expect(screen.getByTestId("engine-progress")).toBeInTheDocument();
  });

  it("offers to install llama.cpp again when the GPU build is needed (M6.7)", async () => {
    let current = engine({
      id: "llamacpp",
      name: "llama.cpp",
      status: "installed",
      version: "llama.cpp b12360 · CPU",
      plan: "llama.cpp b12360 · Vulkan build (36 MB download), runs on the GPU",
      install_bytes: 90_000_000,
      flags: ["--jinja", "--device", "none", "-ngl", "0"],
      message:
        "This llama.cpp build runs on the CPU only, so the language model stays there; install llama.cpp again to bring the GPU build.",
      outdated: true,
    });
    mockApi({
      "GET /api/engines": () => [current],
      "GET /api/jobs": [],
      "POST /api/engines/llamacpp/install": () => {
        current = engine({ ...current, status: "installing", install_job_id: "job1", outdated: false });
        return current;
      },
    });
    render(<Harness />);
    const card = await screen.findByTestId("engine-llamacpp");
    expect(screen.getByTestId("engine-message")).toHaveTextContent("install llama.cpp again");
    await userEvent.click(screen.getByTestId("engine-reinstall"));
    // A prebuilt download from GitHub, not ComfyUI's Python install.
    expect(screen.getByTestId("engine-confirm")).toHaveTextContent("from GitHub: prebuilt programs");
    expect(screen.getByTestId("engine-confirm")).not.toHaveTextContent("ComfyUI");
    await userEvent.click(screen.getByTestId("engine-install-confirm"));
    await waitFor(() =>
      expect(card.querySelector('[data-testid="engine-status"]')).toHaveAttribute("data-status", "installing"),
    );
    expect(screen.queryByTestId("engine-reinstall")).not.toBeInTheDocument();
  });

  it("starts, shows Dynamic VRAM and the loaded model, and frees memory", async () => {
    let current = engine({ status: "installed", version: "ComfyUI v0.45.0 · PyTorch 2.14.1+cu130" });
    mockApi({
      "GET /api/engines": () => [current],
      "GET /api/jobs": [],
      "POST /api/engines/comfyui/start": () => {
        current = {
          ...current,
          status: "running",
          dynamic_vram: true,
          loaded: "z-image-turbo/gguf-q6_k",
          runs: 2,
          loads: 1,
        };
        return current;
      },
      "POST /api/engines/comfyui/release": () => {
        current = { ...current, loaded: null };
        return current;
      },
    });
    render(<Harness />);
    expect(await screen.findByTestId("engine-status")).toHaveTextContent("stopped");
    await userEvent.click(screen.getByTestId("engine-start"));
    expect(await screen.findByTestId("engine-dynamic-vram")).toHaveTextContent("Dynamic VRAM on");
    expect(screen.getByTestId("engine-loaded")).toHaveTextContent("z-image-turbo/gguf-q6_k");
    expect(screen.getByTestId("engine-runs")).toHaveTextContent("Since start: 2 runs · model loads: 1");
    await userEvent.click(screen.getByTestId("engine-release"));
    await waitFor(() => expect(screen.queryByTestId("engine-loaded")).not.toBeInTheDocument());
    expect(screen.getByTestId("engine-stop")).toBeInTheDocument();
  });

  it("warns when ComfyUI fell back to its legacy loader", async () => {
    mockApi({
      "GET /api/engines": [
        engine({
          status: "running",
          dynamic_vram: false,
          message: "Dynamic VRAM is not active (its memory helper (comfy-aimdo) did not load)",
        }),
      ],
      "GET /api/jobs": [],
    });
    render(<Harness />);
    expect(await screen.findByTestId("engine-dynamic-vram")).toHaveTextContent("Legacy loader");
    expect(screen.getByTestId("engine-message")).toHaveTextContent("comfy-aimdo");
  });

  it("merges an engine event without losing the install plan", () => {
    const { plan: _plan, plan_note: _note, ...state } = engine({ status: "running" });
    const merged = applyEngine([engine()], state);
    expect(merged?.[0]?.status).toBe("running");
    expect(merged?.[0]?.plan).toBe(engine().plan);
  });
});
