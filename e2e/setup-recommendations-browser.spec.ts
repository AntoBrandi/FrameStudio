import { expect, test } from "./fixtures";

// M3.2: setup's recommendations follow the machine and its tier. Test
// backends report the simulated RTX 4060 (8 GB, 32 GB RAM).

test("M3.2: recommended local models follow the tier", async ({ page, backend }) => {
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
  const advice = page.getByTestId("recommendations");
  await expect(advice.getByTestId("setup-mode")).toHaveAttribute("data-mode", "hybrid");
  const pack = (id: string) => advice.locator(`[data-testid="pack"][data-pack="${id}"]`);
  await expect(pack("image-starter")).toHaveAttribute("data-preselected", "true");
  await expect(pack("image-starter")).toContainText("Z-Image Turbo");
  await expect(pack("image-starter")).toContainText("GGUF Q6_K");
  await expect(pack("edit-tools")).toHaveAttribute("data-preselected", "true");
  await expect(pack("video-drafts")).toHaveAttribute("data-preselected", "false");
  await expect(pack("offline-director")).toHaveAttribute("data-preselected", "false");
  await expect(advice.getByTestId("setup-total")).toContainText("Preselected: 12 GB to download");

  // As a 24 GB machine: everything local, LTX-2.5 for video drafts.
  await page.getByTestId("machine-tier-select").selectOption("24gb");
  await expect(advice.getByTestId("setup-mode")).toHaveAttribute("data-mode", "local");
  await expect(pack("video-drafts")).toHaveAttribute("data-preselected", "true");
  await expect(pack("video-drafts")).toContainText("LTX-2.5");
  await expect(pack("video-drafts")).toContainText("LTX-2 Community License: conditions apply");
  // As CPU only: hosted models first, the tools still preselected.
  await page.getByTestId("machine-tier-select").selectOption("cpu");
  await expect(advice.getByTestId("setup-mode")).toHaveAttribute("data-mode", "api_first");
  await expect(pack("image-starter")).toHaveAttribute("data-preselected", "false");
  await expect(pack("edit-tools")).toHaveAttribute("data-preselected", "true");
  await page.getByTestId("machine-tier-select").selectOption("auto");
  await expect(advice.getByTestId("setup-mode")).toHaveAttribute("data-mode", "hybrid");
});
