import { expect, startBackend, test } from "./fixtures";

// M3.7 "Done when": the picker shows verified badges and time estimates from
// the committed hardware reports (hw-reports/), and the composer's estimate
// for a local model comes from measured timings. The backend simulates the
// RTX 3060 Laptop the 6 GB report was made on, then the 8 GB desktop, whose
// tier has no report yet (its estimates are scaled from the 6 GB one).

const variant = (id: string) => `[data-testid="model-variant"][data-variant="${id}"]`;

test("M3.7: on the reported machine, variants are verified here and timed as measured", async ({ page }) => {
  test.setTimeout(120_000);
  const backend = await startBackend({
    FRAMESTUDIO_FAKE_HW: "laptop-rtx3060-6gb",
    FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS: "0.3",
  });
  try {
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
    const library = page.getByTestId("model-library");
    const int8 = library.locator(variant("z-image-turbo/int8"));
    await expect(int8.getByTestId("variant-verified")).toHaveText("Verified on 6 GB GPU");
    await expect(int8.getByTestId("variant-verified")).toHaveAttribute("data-here", "true");
    await expect(int8.getByTestId("variant-time")).toHaveAttribute("data-basis", "this_machine");
    await expect(int8.getByTestId("variant-time")).toHaveText(/^~\d+ s a picture$/);
    const wan = library.locator(variant("wan2.2-ti2v-5b/fp8"));
    await expect(wan.getByTestId("variant-verified")).toHaveAttribute("data-here", "true");
    await expect(wan.getByTestId("variant-time")).toHaveText(/^~[\d.]+ min a clip$/);
    await expect(wan.getByTestId("variant-time")).toHaveAttribute("title", /832×480, 2 s, 20 steps\./);

    // The composer: Z-Image Turbo on the local engine (its tiny test variant
    // downloaded offline) is timed from what the INT8 variant measured.
    const engine = page.getByTestId("engine-comfyui");
    await engine.getByTestId("engine-install").click();
    await engine.getByTestId("engine-install-confirm").click();
    await expect(engine.getByTestId("engine-status")).toHaveAttribute("data-status", "installed", {
      timeout: 30_000,
    });
    const tiny = library.locator(variant("z-image-turbo/test-tiny"));
    await tiny.getByTestId("model-download").click();
    await expect(tiny).toHaveAttribute("data-status", "installed", { timeout: 30_000 });

    await page.goto(`${backend.url}/image`);
    await page.getByTestId("model-picker").click();
    await page.getByPlaceholder("Search models…").fill("Z-Image");
    await page.getByTestId("model-option-z-image-turbo").click();
    const estimate = page.getByTestId("estimate");
    await expect(estimate).toHaveText(/^~\d+ s$/);
    await expect(estimate).toHaveAttribute("title", /Measured with INT8 \(ConvRot\) on RTX 3060 Laptop/);
    await expect(estimate).toHaveAttribute("title", /Includes starting the local engine/);
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});

test("M3.7: a tier without a report gets estimates scaled from another", async ({ page, backend }) => {
  // The shared backend simulates the 8 GB desktop.
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
  const library = page.getByTestId("model-library");
  const int8 = library.locator(variant("z-image-turbo/int8"));
  await expect(int8.getByTestId("variant-verified")).toHaveText("Verified on 6 GB GPU");
  await expect(int8.getByTestId("variant-verified")).toHaveAttribute("data-here", "false");
  // The variant curated for 8 GB was timed by the format benchmark on the 6 GB laptop.
  const curated = library.locator(variant("z-image-turbo/gguf-q6_k"));
  await expect(curated).toContainText("Suggested here");
  await expect(curated.getByTestId("variant-time")).toHaveAttribute("data-basis", "other_tier");
  await expect(curated.getByTestId("variant-time")).toHaveAttribute(
    "title",
    /Scaled from RTX 3060 Laptop \(6 GB GPU\)/,
  );

  const advice = await (await backend.api("/api/setup/recommendations")).json();
  const starter = advice.packs.find((p: { id: string }) => p.id === "image-starter");
  expect(starter.models[0].variant.estimate.basis).toBe("other_tier");
});
