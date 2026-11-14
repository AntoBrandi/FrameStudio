import { readdirSync, statSync } from "node:fs";
import path from "node:path";
import { expect, startBackend, test } from "./fixtures";

// M3.4: the model library. Install, pause, resume, verify and delete a
// variant; a gated model needs its license accepted and a token. The backend
// downloads the tiny test models from the fake Hugging Face (offline), slowly
// enough to pause (FRAMESTUDIO_FAKE_HF_DELAY).

test("M3.4: download, pause, resume, verify and remove a local model", async ({ page }) => {
  test.setTimeout(120_000);
  const backend = await startBackend({ FRAMESTUDIO_FAKE_HF_DELAY: "0.12" });
  try {
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
    const library = page.getByTestId("model-library");
    const large = library.locator('[data-testid="model-variant"][data-variant="test-tiny/large"]');
    await expect(large).toHaveAttribute("data-status", "none");
    await large.getByTestId("model-download").click();
    await expect(large).toHaveAttribute("data-status", "downloading");
    await expect(large).toContainText(/Downloading · \d/);
    await large.getByTestId("model-pause").click();
    await expect(large).toHaveAttribute("data-status", "paused");
    const parts = () => readdirSync(path.join(backend.dataDir, "models", "diffusion_models"));
    expect(parts()).toContain("tiny-large.gguf.part");

    await large.getByTestId("model-resume").click();
    await expect(large).toHaveAttribute("data-status", "installed", { timeout: 60_000 });
    await expect(large).toContainText("Installed · checksums verified");
    const weights = path.join(backend.dataDir, "models", "diffusion_models", "tiny-large.gguf");
    expect(statSync(weights).size).toBe(40 * 1024 * 1024);
    // The Hugging Face connection was switched on by the download (no key needed).
    const hf = (await (await backend.api("/api/connections")).json()).find(
      (c: { provider: string }) => c.provider === "huggingface",
    );
    expect(hf.enabled).toBe(true);

    await large.getByTestId("model-verify").click();
    await expect(large).toHaveAttribute("data-status", "installed", { timeout: 30_000 });
    await large.getByTestId("model-remove").click();
    await expect(large).toHaveAttribute("data-status", "none");
    expect(parts()).not.toContain("tiny-large.gguf");
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});

test("M3.4: a gated model needs its license accepted and a token", async ({ page, backend }) => {
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
  const library = page.getByTestId("model-library");
  const gated = library.locator('[data-testid="model-variant"][data-variant="test-gated/default"]');
  await gated.getByTestId("model-download").click();
  const dialog = gated.getByTestId("license-dialog");
  await expect(dialog).toContainText("Accept the Test license to download this model");
  await dialog.getByTestId("accept-license").click();
  await expect(gated).toHaveAttribute("data-status", "failed", { timeout: 30_000 });
  await expect(gated).toContainText("add a token in Settings › Connections");

  const card = page.getByTestId("connection-huggingface");
  await card.getByTestId("add-token").click();
  await card.getByTestId("api-key-input").fill("fs-test-ok-hf-e2e-0123456789");
  await card.getByTestId("connect-key").click();
  await expect(card).toContainText("6789");
  await gated.getByTestId("model-resume").click();
  await expect(gated).toHaveAttribute("data-status", "installed", { timeout: 30_000 });

  // Commercial use only hides models whose license limits it.
  await page.getByTestId("commercial-only").check();
  await expect(library.locator('[data-testid="library-model"][data-model="test-gated"]')).toHaveCount(0);
  await expect(library.locator('[data-testid="library-model"][data-model="flux2-dev"]')).toHaveCount(0);
  await expect(library.locator('[data-testid="library-model"][data-model="z-image-turbo"]')).toHaveCount(1);
  await gated.page().getByTestId("commercial-only").uncheck();
  await library
    .locator('[data-testid="model-variant"][data-variant="test-gated/default"]')
    .getByTestId("model-remove")
    .click();
});
