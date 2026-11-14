import { expect, test } from "./fixtures";

// M3.1: the machine as the local models see it. Test backends report the
// simulated "desktop-rtx4060-8gb" (FRAMESTUDIO_FAKE_HW in fixtures.ts).

test("M3.1: Settings › Machine shows the profile and the tier can be set by hand", async ({ page, backend }) => {
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/settings`);
  const machine = page.getByTestId("machine");
  await expect(machine.getByTestId("machine-gpu")).toHaveText("NVIDIA GeForce RTX 4060");
  await expect(machine.getByTestId("machine-tier")).toHaveText("8 GB GPU");
  await expect(machine).toContainText("compute 8.9 · FP8");
  await expect(machine).toContainText("Simulated: desktop-rtx4060-8gb");

  await machine.getByTestId("machine-tier-select").selectOption("12gb");
  await expect(machine.getByTestId("machine-tier")).toHaveText("12 GB GPU");
  await expect(machine).toContainText("(set by hand; detected as 8 GB GPU)");
  await page.reload();
  await expect(page.getByTestId("machine-tier")).toHaveText("12 GB GPU");
  const report = await (await backend.api("/api/hardware")).json();
  expect(report.profile).toMatchObject({ tier: "12gb", detected_tier: "8gb", tier_overridden: true });

  // The home page shows it too; then back to automatic.
  await page.goto(`${backend.url}/`);
  await expect(page.getByTestId("home-gpu")).toHaveText("NVIDIA GeForce RTX 4060 · 8 GB");
  await expect(page.getByTestId("home-tier")).toHaveText("12 GB GPU");
  await page.goto(`${backend.url}/settings`);
  await page.getByTestId("machine-tier-select").selectOption("auto");
  await expect(page.getByTestId("machine-tier")).toHaveText("8 GB GPU");
});
