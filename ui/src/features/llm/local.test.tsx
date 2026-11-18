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

describe("this computer", () => {
  it("says what to install first", async () => {
    mockApi({ "GET /api/llm/local": { engine_installed: false, placement: "cpu", models: [], pass_mark: 0.9 } });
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
      "GET /api/llm/local": {
        engine_installed: true,
        placement: "cpu",
        pass_mark: 0.9,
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
      },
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
});
