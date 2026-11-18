import { expect, type Page, startBackend, test } from "./fixtures";

// M3.5 "Done when", on simulated machines (FRAMESTUDIO_FAKE_HW), the fake
// Hugging Face and the stand-in providers: each path reaches a first image.
// A CPU-only machine goes hosted with nothing to download; an 8 GB GPU
// downloads its image pack (the tiny test variant the fake Hugging Face
// serves) and makes the first image on the stand-in ComfyUI.

async function next(page: Page) {
  await page.getByTestId("setup-next").click();
}

test("M3.5: a CPU-only machine reaches a first image with nothing to download", async ({ page }) => {
  test.setTimeout(120_000);
  const backend = await startBackend({ FRAMESTUDIO_SKIP_SETUP: "0", FRAMESTUDIO_FAKE_HW: "cpu-only" });
  try {
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/assets`);
    await expect(page).toHaveURL(/\/setup$/); // the gate
    await expect(page.getByText("Welcome to FrameStudio")).toBeVisible();
    await page.getByTestId("setup-start").click();

    await expect(page.getByTestId("setup-tier")).toHaveText("CPU only");
    await next(page);
    await expect(page.getByTestId("setup-mode-api_first")).toHaveAttribute("aria-checked", "true");
    await expect(page.getByTestId("setup-mode-api_first")).toContainText("Recommended for this machine");
    await next(page);

    // No models step: straight to the providers.
    await expect(page.getByTestId("setup-step-connect")).toBeVisible();
    const google = page.getByTestId("connection-google");
    await google.getByTestId("api-key-input").fill("fs-test-ok-google-0123456789");
    await google.getByTestId("connect-key").click();
    await expect(google).toContainText("6789");
    await next(page);

    await expect(page.getByTestId("setup-step-first")).toBeVisible();
    await expect(page.getByTestId("setup-first-route")).toContainText("Nano Banana");
    await page.getByTestId("setup-first-generate").click();
    await expect(page.getByTestId("setup-first-result")).toBeVisible({ timeout: 30_000 });
    expect(await (await backend.api("/api/local-models/installs")).json()).toEqual([]); // nothing downloaded

    await page.getByTestId("setup-open").click();
    await expect(page).toHaveURL(/\/image\?view=/);
    await expect(page.getByTestId("asset-viewer")).toBeVisible();
    const settings = await (await backend.api("/api/settings")).json();
    expect(settings.setup).toBe("done");
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});

const LOCAL = [
  { hw: "desktop-rtx4060-8gb", tier: "8 GB GPU", mode: "hybrid", variant: "gguf-q6_k" },
  { hw: "rtx4090-24gb", tier: "24 GB GPU", mode: "local", variant: "bf16" },
];

for (const machine of LOCAL) {
  test(`M3.5: on a machine with ${machine.tier}, the pack downloads and the first image is local`, async ({ page }) => {
    test.setTimeout(150_000);
    const backend = await startBackend({
      FRAMESTUDIO_SKIP_SETUP: "0",
      FRAMESTUDIO_FAKE_HW: machine.hw,
      FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS: "0.3",
      FRAMESTUDIO_FAKE_HF_DELAY: "0.02",
    });
    try {
      await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/`);
      await page.getByTestId("setup-start").click();
      await expect(page.getByTestId("setup-tier")).toHaveText(machine.tier);
      await next(page);
      await expect(page.getByTestId(`setup-mode-${machine.mode}`)).toHaveAttribute("aria-checked", "true");
      await next(page);

      // The packs for this tier, preselected; the Offline Director (M6.7) is offered, not preselected.
      const starter = page.getByTestId("setup-pack-image-starter");
      await expect(starter.getByTestId("setup-pack-check")).toBeChecked();
      await expect(page.getByTestId("setup-pack-edit-tools").getByTestId("setup-pack-check")).toBeChecked();
      const director = page.getByTestId("setup-pack-offline-director").getByTestId("setup-pack-check");
      await expect(director).toBeEnabled();
      await expect(director).not.toBeChecked();
      await expect(starter.getByTestId("setup-variant-z-image-turbo")).toHaveValue(machine.variant);
      const video = page.getByTestId("setup-pack-video-drafts").getByTestId("setup-pack-check");
      if (await video.isChecked()) {
        // LTX-2.5's license must be accepted before downloading.
        await expect(page.getByTestId("setup-licenses")).toContainText("LTX-2 Community License");
        await expect(page.getByTestId("setup-next")).toBeDisabled();
        await page.getByTestId("setup-accept-licenses").check();
        await expect(page.getByTestId("setup-next")).toBeEnabled();
      }
      // Offline, the fake Hugging Face serves only the test files: keep the image pack alone.
      for (const id of ["edit-tools", "image-quality", "video-drafts"]) {
        await page.getByTestId(`setup-pack-${id}`).getByTestId("setup-pack-check").uncheck();
      }
      await starter.getByTestId("setup-variant-z-image-turbo").selectOption("test-tiny");
      await expect(page.getByTestId("setup-download-total")).toContainText("to download");
      await next(page);
      await next(page); // no keys: everything local

      await expect(page.getByTestId("setup-step-download")).toBeVisible();
      await expect(page.getByTestId("setup-download-engine")).toBeVisible();
      const model = page.locator('[data-testid="setup-download-model"][data-model="z-image-turbo/test-tiny"]');
      await expect(model).toHaveAttribute("data-status", "installed", { timeout: 60_000 });
      await expect(page.getByTestId("setup-download-engine")).toHaveAttribute("data-status", "installed");
      await next(page);

      await expect(page.getByTestId("setup-first-route")).toContainText("Z-Image Turbo (local)", { timeout: 15_000 });
      await page.getByTestId("setup-first-generate").click();
      await expect(page.getByTestId("setup-first-result")).toBeVisible({ timeout: 60_000 });
      await expect(page.getByTestId("setup-first-result")).toContainText("Made with Z-Image Turbo (local)");
      await page.getByTestId("setup-open").click();
      await expect(page.getByTestId("asset-viewer")).toBeVisible();

      // Re-runnable from Settings.
      await page.goto(`${backend.url}/settings`);
      await page.getByTestId("setup-again").click();
      await expect(page).toHaveURL(/\/setup$/);
      await expect(page.getByText("Welcome to FrameStudio")).toBeVisible();
    } finally {
      await page.goto("about:blank");
      await backend.stop();
    }
  });
}
