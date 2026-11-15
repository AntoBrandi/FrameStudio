import { expect, type Page, startBackend, test } from "./fixtures";

// M3.8 "Done when", on the stand-in stable-diffusion.cpp: a CPU-only machine
// and a Vulkan machine (simulated) each install stable-diffusion.cpp from
// Settings › Machine, download Z-Image Turbo's tiny test variant, and make a
// still from the Image page: the same composer path ComfyUI takes on NVIDIA.
// The router sends the job to stable-diffusion.cpp because ComfyUI is weakest
// on these machines; ComfyUI is never installed.

function card(page: Page, prompt: string) {
  return page.getByTestId("generation-card").and(page.getByLabel(prompt, { exact: true }));
}

const MACHINES = [
  { hw: "cpu-only", build: "CPU build" },
  { hw: "rx7800xt-vulkan-16gb", build: "Vulkan build" },
];

for (const machine of MACHINES) {
  test(`M3.8: a still on stable-diffusion.cpp on ${machine.hw}`, async ({ page }) => {
    test.setTimeout(120_000);
    const backend = await startBackend({
      FRAMESTUDIO_FAKE_HW: machine.hw,
      FRAMESTUDIO_FAKE_SDCPP_INSTALL_SECONDS: "0.2",
      FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS: "0.2",
    });
    try {
      await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
      const engine = page.getByTestId("engine-sdcpp");
      await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "missing");
      await expect(engine).toContainText(`stable-diffusion.cpp master-1104-5dcfa79 · ${machine.build}`);
      await engine.getByTestId("engine-install").click();
      await expect(engine.getByTestId("engine-confirm")).toContainText("checked against their pinned checksum");
      await engine.getByTestId("engine-install-confirm").click();
      await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "installed", {
        timeout: 30_000,
      });

      const variant = page
        .getByTestId("model-library")
        .locator('[data-testid="model-variant"][data-variant="z-image-turbo/test-tiny"]');
      await variant.getByTestId("model-download").click();
      await expect(variant).toHaveAttribute("data-status", "installed", { timeout: 30_000 });

      await page.goto(`${backend.url}/image`);
      await page.getByTestId("model-picker").click();
      await page.getByPlaceholder("Search models…").fill("Z-Image");
      await page.getByTestId("model-option-z-image-turbo").click();
      await expect(page.getByTestId("model-picker")).toContainText("Z-Image Turbo");
      const prompt = `a red kite on ${machine.hw}, sd.cpp e2e`;
      await page.getByTestId("prompt-input").fill(prompt);
      await page.getByTestId("generate-button").click();
      const made = card(page, prompt);
      await expect(made).toHaveAttribute("data-status", "succeeded", { timeout: 30_000 });

      const engines = await (await backend.api("/api/engines")).json();
      const byId = Object.fromEntries(engines.map((e: { id: string }) => [e.id, e]));
      expect(byId.sdcpp.runs).toBe(1); // stable-diffusion.cpp made it
      expect(byId.comfyui.status).toBe("missing"); // ComfyUI was never needed

      // Settings › Machine shows it running with the model loaded.
      await page.goto(`${backend.url}/settings`);
      await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "running");
      await expect(engine.getByTestId("engine-loaded")).toContainText("z-image-turbo/test-tiny");
    } finally {
      await page.goto("about:blank");
      await backend.stop();
    }
  });
}
