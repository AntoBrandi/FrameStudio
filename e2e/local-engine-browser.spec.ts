import { expect, type Page, startBackend, test } from "./fixtures";

// M3.3 on the stand-in ComfyUI (FRAMESTUDIO_FAKE_PROVIDERS): install the local
// engine from Settings › Machine, download Z-Image Turbo's tiny test variant
// from the fake Hugging Face, then run it from the Image page with live
// progress and Cancel. The second run keeps the model loaded, Free GPU memory
// unloads it, and a forced out-of-memory error comes back as advice.

function card(page: Page, prompt: string) {
  return page.getByTestId("generation-card").and(page.getByLabel(prompt, { exact: true }));
}

async function generate(page: Page, prompt: string) {
  await page.getByTestId("prompt-input").fill(prompt);
  await page.getByTestId("generate-button").click();
  return card(page, prompt);
}

test("M3.3: install the local engine and run Z-Image Turbo on it", async ({ page }) => {
  test.setTimeout(150_000);
  const backend = await startBackend({
    FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS: "0.4",
    FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS: "0.3",
  });
  try {
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
    const engine = page.getByTestId("engine-comfyui");
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "missing");
    await expect(engine).toContainText("ComfyUI v0.45.0 · PyTorch 2.14.1 for CUDA 13.0");
    await engine.getByTestId("engine-install").click();
    await expect(engine.getByTestId("engine-confirm")).toContainText("from GitHub");
    await engine.getByTestId("engine-install-confirm").click();
    await expect(engine.getByTestId("engine-progress")).toBeVisible();
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "installed", {
      timeout: 30_000,
    });

    const variant = page
      .getByTestId("model-library")
      .locator('[data-testid="model-variant"][data-variant="z-image-turbo/test-tiny"]');
    await variant.getByTestId("model-download").click();
    await expect(variant).toHaveAttribute("data-status", "installed", { timeout: 30_000 });

    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/image`);
    await page.getByTestId("model-picker").click();
    await page.getByPlaceholder("Search models…").fill("Z-Image");
    await page.getByTestId("model-option-z-image-turbo").click();
    await expect(page.getByTestId("model-picker")).toContainText("Z-Image Turbo");

    // Cancel midway: ComfyUI is interrupted and nothing is saved.
    const cancelled = await generate(page, "a kite to cancel, local e2e");
    // Running, with live progress from ComfyUI's sampler steps.
    const bar = cancelled.getByRole("progressbar");
    await expect
      .poll(async () => Number(await bar.getAttribute("aria-valuenow")), { timeout: 30_000 })
      .toBeGreaterThan(0);
    await cancelled.getByRole("button", { name: "Cancel" }).click();
    await expect(cancelled).toHaveAttribute("data-status", "cancelled");

    const first = await generate(page, "a red kite, local e2e");
    await expect(first).toHaveAttribute("data-status", "succeeded", { timeout: 30_000 });
    const second = await generate(page, "a blue kite, local e2e");
    await expect(second).toHaveAttribute("data-status", "succeeded", { timeout: 30_000 });
    // The second run found the model still loaded.
    const [state] = await (await backend.api("/api/engines")).json();
    expect([state.runs, state.loads]).toEqual([2, 1]);

    // A forced out-of-memory error becomes advice.
    const oom = await generate(page, "force out of memory, local e2e");
    await expect(oom).toHaveAttribute("data-status", "failed", { timeout: 30_000 });
    await expect(oom).toContainText("Out of GPU memory running Z-Image Turbo (Test (tiny))");

    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "running");
    await expect(engine.getByTestId("engine-dynamic-vram")).toHaveText("Dynamic VRAM on");
    await expect(engine.getByTestId("engine-loaded")).toContainText("z-image-turbo/test-tiny");
    await expect(engine.getByTestId("engine-runs")).toHaveText("Since start: 2 runs · model loads: 1");
    await engine.getByTestId("engine-release").click();
    await expect(engine.getByTestId("engine-loaded")).toHaveCount(0);
    await engine.getByTestId("engine-stop").click();
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "installed");
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});
