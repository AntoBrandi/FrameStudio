import { expect, startBackend, test } from "./fixtures";

// M6.7: the offline Director on the stand-in llama.cpp (FRAMESTUDIO_FAKE_PROVIDERS),
// with no key connected. Install llama.cpp from Settings › Machine, download
// Qwen3-VL 4B's tiny test variant, pass the tool-call check in Settings ›
// Language models, choose the GPU, and the Director runs on it: a script
// becomes elements, a shot list and questions, all on this computer.

const SCRIPT = [
  "EXT. DINER - NIGHT",
  "Rain hammers the neon sign. Maya pushes through the door. Lou looks up from the counter.",
].join("\n");

test("M6.7: the Director runs on a model on this computer", async ({ page }) => {
  test.setTimeout(150_000);
  // Its own backend: a local model offered here must not reach other specs.
  const backend = await startBackend({ FRAMESTUDIO_FAKE_LLAMA_INSTALL_SECONDS: "0.3" });
  try {
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
    const local = page.getByTestId("local-llm");
    await expect(local.getByTestId("local-llm-empty")).toContainText("install llama.cpp");

    // The engine: on the simulated RTX 4060 (8 GB) it runs on the CPU.
    const engine = page.getByTestId("engine-llamacpp");
    await expect(engine).toContainText("runs on the CPU");
    await engine.getByTestId("engine-install").click();
    await engine.getByTestId("engine-install-confirm").click();
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "installed", {
      timeout: 30_000,
    });

    // The model, from the (fake) Hugging Face.
    const variant = page
      .getByTestId("model-library")
      .locator('[data-testid="model-variant"][data-variant="qwen3-vl-4b/test-tiny"]');
    await variant.getByTestId("model-download").click();
    await expect(variant).toHaveAttribute("data-status", "installed", { timeout: 30_000 });

    // Not offered until it passes the tool-call check.
    const row = local.getByTestId("local-llm-model");
    await expect(row).toHaveAttribute("data-offered", "false");
    await expect(row).toContainText("Not checked yet");
    await expect(local.getByTestId("local-llm-note")).toContainText("runs on the CPU here");
    await row.getByTestId("local-llm-check").click();
    await expect(row.getByTestId("local-check")).toContainText("50 of 50 calls valid", { timeout: 60_000 });
    await expect(row).toHaveAttribute("data-offered", "true");
    await expect(page.getByTestId("language-models")).toBeVisible();

    // Where it runs: Automatic keeps the 8 GB card for pictures; the GPU by hand.
    // The install brought the GPU (Vulkan) build, so nothing more to download.
    await expect(local.getByTestId("local-llm-where-auto")).toHaveText("Automatic (CPU)");
    await expect(local.getByTestId("local-llm-where-auto")).toHaveAttribute("aria-checked", "true");
    await expect(row.getByTestId("local-gpu-fit")).toHaveText("Fits in GPU memory.");
    await local.getByTestId("local-llm-where-gpu").click();
    await expect(local.getByTestId("local-llm-note")).toContainText("runs on the GPU as chosen");
    await expect(local.getByTestId("local-llm-outdated")).toHaveCount(0);
    await expect(engine).toContainText("runs on the GPU");

    // The Director, with nothing hosted connected, works on it.
    const project = await (
      await backend.api("/api/projects", { method: "POST", body: JSON.stringify({ name: "Offline" }) })
    ).json();
    await page.goto(`${backend.url}/studio/${project.id}?director=true`);
    const panel = page.getByTestId("director-panel");
    await expect(panel.getByTestId("director-empty")).toContainText("local/qwen3-vl-4b");
    const input = panel.getByTestId("director-input");
    await input.fill(SCRIPT);
    await input.press("Enter");
    await expect(panel.getByTestId("director-question")).toBeVisible({ timeout: 30_000 });
    await expect(panel.getByTestId("director-model")).toHaveText("local/qwen3-vl-4b");
    await expect(panel.getByTestId("director-tool").filter({ hasText: "Wrote the shot list" })).toHaveAttribute(
      "data-status",
      "done",
    );
    const elements = await (await backend.api(`/api/elements?project_id=${project.id}`)).json();
    expect(elements.map((e: { handle: string }) => e.handle).sort()).toEqual(["lou", "maya"]);
    // Nothing billed: the session's language model cost is zero.
    await panel.getByTestId("director-usage").click();
    await expect(page.getByTestId("usage-facts")).toContainText("$0.00");
    // It ran on the GPU: llama.cpp started with --fit and holds the GPU lane.
    const engines = await (await backend.api("/api/engines")).json();
    const llama = engines.find((e: { id: string }) => e.id === "llamacpp");
    expect(llama.flags).toContain("--fit");
    expect(llama.status).toBe("running");
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});
