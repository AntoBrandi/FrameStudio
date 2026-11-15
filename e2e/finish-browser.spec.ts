import { expect, test } from "./fixtures";

// M3.6: draft locally, finish with the API. A clip from a local model (the
// mock engine here) goes to Seedance in one click: its first frame starts the
// new clip, with the draft's prompt (offline stand-in for BytePlus).

test("M3.6: Finish sends a local draft's first frame and prompt to Seedance", async ({ page, backend }) => {
  const run = Date.now().toString(36);
  const response = await backend.api("/api/connections/byteplus", {
    method: "PUT",
    body: JSON.stringify({ api_key: "fs-test-ok-byteplus-0123456789" }),
  });
  expect(response.status).toBe(200);
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/video`);
  await expect(page.getByTestId("model-picker")).toContainText("Mock engine");
  const prompt = `a red kite over the sea, finish e2e ${run}`;
  await page.getByTestId("prompt-input").fill(prompt);
  await page.getByTestId("generate-button").click();
  const draft = page.getByTestId("generation-card").and(page.getByLabel(prompt, { exact: true }));
  await expect(draft).toHaveAttribute("data-status", "succeeded", { timeout: 30_000 });

  await draft.getByTestId("open-viewer").click();
  await page.getByTestId("handoff-finish").click();
  await expect(page.getByText("on Seedance 2.0")).toBeVisible();
  await expect(page.getByTestId("model-picker")).toContainText("Seedance 2.0");
  await expect(page.getByTestId("start-frame")).toContainText("Start frame");
  await expect(page.getByTestId("prompt-input")).toContainText(prompt);

  await page.getByTestId("generate-button").click();
  let clip: { model_id: string; start_frame: string | null; status: string; prompt: string } | undefined;
  await expect
    .poll(
      async () => {
        const generations = await (await backend.api("/api/generations?mode=video")).json();
        clip = generations.find(
          (g: { prompt: string; model_id: string }) => g.prompt === prompt && g.model_id !== "mock",
        );
        return clip?.status;
      },
      { timeout: 30_000 },
    )
    .toBe("succeeded");
  const generations = await (await backend.api("/api/generations?mode=video")).json();
  const original = generations.find(
    (g: { prompt: string; model_id: string }) => g.prompt === prompt && g.model_id === "mock",
  );
  expect(clip!.model_id).toBe("seedance-2-0");
  expect(clip!.start_frame).toBeTruthy();
  expect(clip!.start_frame).not.toBe(original.asset.id); // a new picture: the draft's first frame
});
