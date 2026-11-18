import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { describe, expect, it } from "vitest";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { LocalModelsSection } from "./LocalModelsSection";

// M6.7: language models on this computer and their tool-call check.

function Wrap({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const model = (patch: Record<string, unknown> = {}) => ({
  model_id: "qwen3-vl-4b",
  variant_id: "gguf-q4_k_m",
  name: "Qwen3-VL 4B",
  vision: true,
  offered: false,
  check: null,
  ...patch,
});

const local = (patch: Record<string, unknown> = {}) => ({
  engine_installed: true,
  choice: "auto",
  placement: "cpu",
  automatic: "cpu",
  has_gpu: true,
  note: null as string | null,
  outdated: false,
  pass_mark: 0.9,
  models: [model()],
  ...patch,
});

describe("this computer", () => {
  it("says what to install first", async () => {
    mockApi({ "GET /api/llm/local": local({ engine_installed: false, has_gpu: false, models: [] }) });
    render(
      <Wrap>
        <LocalModelsSection />
      </Wrap>,
    );
    expect(await screen.findByTestId("local-llm-empty")).toHaveTextContent("install llama.cpp");
  });

  it("shows each model's check and starts one", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/llm/local": local({
        has_gpu: false,
        models: [
          model(),
          model({
            model_id: "gemma-4-e4b",
            name: "Gemma 4 E4B",
            offered: true,
            check: { valid: 0.96, right: 0.92, passed: true, checked_at: "x", seconds: 300, source: "this machine" },
          }),
          model({
            model_id: "tiny",
            name: "Tiny",
            check: { valid: 0.7, right: 0.6, passed: false, checked_at: "x", seconds: 60, source: "bundled" },
          }),
        ],
      }),
      "POST /api/llm/local/qwen3-vl-4b/check": { job_id: "j1" },
    });
    render(
      <Wrap>
        <LocalModelsSection />
      </Wrap>,
    );
    const rows = await screen.findAllByTestId("local-llm-model");
    expect(screen.getByText(/Runs on the CPU/)).toBeInTheDocument();
    expect(rows[0]).toHaveTextContent("Not checked yet");
    expect(rows[1]).toHaveAttribute("data-offered", "true");
    expect(rows[1]).toHaveTextContent("Passed the tool-call check: 48 of 50 calls valid.");
    expect(rows[2]).toHaveTextContent("Did not pass the tool-call check: 35 of 50 calls valid (needs 45)");
    expect(rows[2]).toHaveTextContent("checked by FrameStudio");
    await user.click(screen.getAllByTestId("local-llm-check")[0]!);
    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path === "/api/llm/local/qwen3-vl-4b/check")).toBe(true),
    );
  });

  it("chooses where the model runs, with what fits the GPU (M6.7)", async () => {
    const user = userEvent.setup();
    let current = local({
      note: "The language model runs on the CPU here, so the GPU stays free for pictures and clips.",
      models: [
        model({ gpu_fit: { rating: "fits", reason: "Fits in GPU memory." } }),
        model({
          model_id: "gemma-4-e4b",
          name: "Gemma 4 E4B",
          gpu_fit: { rating: "offload", reason: "Part of it stays on the CPU: slower than all on the GPU." },
        }),
      ],
    });
    mockApi({
      "GET /api/llm/local": () => current,
      "PATCH /api/settings": () => {
        // A CPU-only build was installed earlier: the GPU needs another one.
        current = { ...current, choice: "gpu", note: "The language model runs on the GPU as chosen.", outdated: true };
        return {};
      },
      "POST /api/engines/llamacpp/install": { id: "llamacpp", status: "installing" },
    });
    render(
      <Wrap>
        <LocalModelsSection />
      </Wrap>,
    );
    const auto = await screen.findByTestId("local-llm-where-auto");
    expect(auto).toHaveTextContent("Automatic (CPU)");
    expect(auto).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("local-llm-note")).toHaveTextContent("the GPU stays free");
    const fits = screen.getAllByTestId("local-gpu-fit");
    expect(fits[0]).toHaveTextContent("Fits in GPU memory.");
    expect(fits[1]).toHaveTextContent("Part of it stays on the CPU");
    await user.click(screen.getByTestId("local-llm-where-gpu"));
    expect(screen.getByTestId("local-llm-where-gpu")).toHaveAttribute("aria-checked", "true");
    await waitFor(() =>
      expect(requests.find((r) => r.method === "PATCH" && r.path === "/api/settings")?.body).toEqual({
        llm_placement: "gpu",
      }),
    );
    expect(await screen.findByTestId("local-llm-outdated")).toHaveTextContent("runs on the CPU only");
    expect(screen.getByTestId("local-llm-note")).toHaveTextContent("Takes effect with the Director's next reply.");
    await user.click(screen.getByTestId("local-llm-install-gpu"));
    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path === "/api/engines/llamacpp/install")).toBe(true),
    );
  });

  it("shows no choice on a machine without a GPU", async () => {
    mockApi({ "GET /api/llm/local": local({ has_gpu: false }) });
    render(
      <Wrap>
        <LocalModelsSection />
      </Wrap>,
    );
    await screen.findByTestId("local-llm-model");
    expect(screen.queryByTestId("local-llm-placement")).not.toBeInTheDocument();
    expect(screen.getByText(/Runs on the CPU/)).toBeInTheDocument();
  });
});
