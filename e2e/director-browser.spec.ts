import { expect, startBackend, test } from "./fixtures";

// M6.3: the Director panel with the offline (scripted) model. A pasted
// script becomes elements and a shot list; the Director asks two questions,
// asks to spend, makes a keyframe and looks at it. Every card type is used:
// reasoning, tool lines, questions with paging, approval, live results,
// numbered prompts, usage; the session survives a reload.

const SCRIPT = [
  "EXT. DINER - NIGHT",
  "Rain hammers the neon sign. Maya pushes through the door. Lou looks up from the counter.",
  "",
  "INT. DINER - NIGHT",
  "Maya sits in the last booth. Lou pours coffee without asking.",
].join("\n");

test("M6.3: a scripted session through every card of the Director panel", async ({ page, backend }) => {
  test.setTimeout(120_000);
  await backend.api("/api/connections/anthropic", {
    method: "PUT",
    body: JSON.stringify({ api_key: "fs-test-ok-anthropic-0123456789" }),
  });
  const run = Math.random().toString(36).slice(2, 7);
  const project = await (
    await backend.api("/api/projects", { method: "POST", body: JSON.stringify({ name: `Diner ${run}` }) })
  ).json();

  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/studio/${project.id}?director=true`);
  const panel = page.getByTestId("director-panel");
  await expect(panel.getByTestId("director-empty")).toContainText("claude-opus-5-5");

  // A first message starts a session; the offline Director says what it does.
  const input = panel.getByTestId("director-input");
  await input.fill("hi");
  await input.press("Enter");
  await expect(panel.getByTestId("director-tab")).toHaveCount(1);
  await expect(panel.getByTestId("director-reply").last()).toContainText("Paste a script");

  // The script: reasoning, tool lines, then two questions on two pages.
  await input.fill(SCRIPT);
  await input.press("Enter");
  const question = panel.getByTestId("director-question");
  await expect(question).toBeVisible({ timeout: 30_000 });
  await expect(panel.getByTestId("director-reasoning").first()).toContainText("brief and the existing elements");
  const tools = panel.getByTestId("director-tool");
  await expect(tools.filter({ hasText: "Made an element" })).toHaveCount(2);
  await expect(tools.filter({ hasText: "Wrote the shot list" })).toHaveAttribute("data-status", "done");
  await expect(question.getByTestId("question-page")).toHaveText("1 of 2");
  await question.getByRole("radio", { name: "Film noir" }).click();
  await question.getByRole("button", { name: "Next", exact: true }).click();
  await expect(question.getByTestId("question-page")).toHaveText("2 of 2");
  await question.getByRole("radio", { name: "1" }).click();
  await question.getByRole("button", { name: "Submit" }).click();

  // Spending waits for approval, with its estimate; then the keyframe arrives.
  const approval = panel.getByTestId("director-approval");
  await expect(approval).toContainText("5 keyframes for 5 shots");
  await expect(approval.getByTestId("approval-estimate")).not.toBeEmpty();
  await approval.getByRole("button", { name: "Approve" }).click();
  await expect(panel.getByTestId("director-result").first()).toHaveAttribute("data-status", "succeeded", {
    timeout: 30_000,
  });
  await expect(panel.getByTestId("director-seen").locator("img")).toHaveCount(1);
  await expect(panel.getByTestId("director-reply").last()).toContainText("Keyframe 1 is in the project");
  await expect(panel.getByTestId("director-tab")).toHaveAttribute("data-status", "idle");

  // What the Director made is in the project.
  const elements = await (await backend.api(`/api/elements?project_id=${project.id}`)).json();
  expect(elements.map((e: { handle: string }) => e.handle).sort()).toEqual(["lou", "maya"]);
  const board = await (
    await backend.api(`/api/tools/read_shot_list?project_id=${project.id}`, { method: "POST", body: "{}" })
  ).json();
  expect(board.scenes).toHaveLength(2);

  // Usage: tokens and GPU time of this session.
  await panel.getByTestId("director-usage").click();
  const facts = page.getByTestId("usage-facts");
  await expect(facts).toContainText(/\d+(\.\d)?k? in/);
  await page.keyboard.press("Escape");

  // The proposed prompt goes to the composer.
  const prompt = panel.getByTestId("director-prompt").first();
  await expect(prompt).toContainText("Rain hammers the neon sign");
  await prompt.getByRole("button", { name: "Use prompt 1 in the composer" }).click();
  await expect(page.getByTestId("workspace")).toHaveAttribute("data-tab", "assets");
  await expect(page.getByTestId("prompt-input")).toContainText("Rain hammers the neon sign");

  // Full window and back; the session is still there after a reload.
  await panel.getByRole("button", { name: "Fill the window" }).click();
  await expect(panel).toHaveAttribute("data-expanded", "true");
  await panel.getByRole("button", { name: "Back to the side" }).click();
  await page.reload();
  await expect(page.getByTestId("director-panel").getByTestId("director-reply").last()).toContainText(
    "Keyframe 1 is in the project",
  );
});

test("M6.4: a skill is visible in chat and changes what the Director does", async ({ page, backend }) => {
  test.setTimeout(90_000);
  await backend.api("/api/connections/anthropic", {
    method: "PUT",
    body: JSON.stringify({ api_key: "fs-test-ok-anthropic-0123456789" }),
  });
  const run = Math.random().toString(36).slice(2, 7);
  const project = await (
    await backend.api("/api/projects", { method: "POST", body: JSON.stringify({ name: `Skills ${run}` }) })
  ).json();
  await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/studio/${project.id}?director=true`);
  const panel = page.getByTestId("director-panel");
  const input = panel.getByTestId("director-input");
  await input.fill(SCRIPT);
  await panel.getByTestId("director-skills").click();
  await page.getByTestId("director-skill").filter({ hasText: "/script-to-shotlist" }).click();
  await expect(input).toHaveValue(/^\/script-to-shotlist EXT\. DINER/);
  await input.press("Enter");
  await expect(panel.getByTestId("director-skill-chip")).toHaveText("Skill: /script-to-shotlist");
  await expect(panel.getByTestId("director-reply").first()).toContainText("Following the Script to shot list skill");
  // The skill plans without generating: questions, then no approval card.
  const question = panel.getByTestId("director-question");
  await expect(question).toBeVisible({ timeout: 30_000 });
  await question.getByRole("button", { name: "Skip" }).click();
  await expect(panel.getByTestId("director-reply").last()).toContainText("stops before generating");
  await expect(panel.getByTestId("director-approval")).toHaveCount(0);
  const board = await (
    await backend.api(`/api/tools/read_shot_list?project_id=${project.id}`, { method: "POST", body: "{}" })
  ).json();
  expect(board.scenes).toHaveLength(2);
});

test("M6.5: a pasted script becomes a playable rough cut of keyframes and clips", async ({ page }) => {
  test.setTimeout(150_000);
  // Its own backend: Auto must pick the mock engine, whatever other specs connected.
  const backend = await startBackend();
  await backend.api("/api/settings", { method: "PATCH", body: JSON.stringify({ mock_latency_seconds: 0.1 }) });
  try {
    await backend.api("/api/connections/anthropic", {
      method: "PUT",
      body: JSON.stringify({ api_key: "fs-test-ok-anthropic-0123456789" }),
    });
    const run = Math.random().toString(36).slice(2, 7);
    const project = await (
      await backend.api("/api/projects", { method: "POST", body: JSON.stringify({ name: `Cut ${run}` }) })
    ).json();
    await page.goto(`${backend.url}/auth/login?token=${backend.token}&next=/studio/${project.id}?director=true`);
    const panel = page.getByTestId("director-panel");
    const input = panel.getByTestId("director-input");

    // The Director plans, asks, and asks to spend on keyframes for every shot.
    await input.fill(SCRIPT);
    await input.press("Enter");
    const question = panel.getByTestId("director-question");
    await expect(question).toBeVisible({ timeout: 30_000 });
    await question.getByRole("button", { name: "Skip" }).click();
    const approval = panel.getByTestId("director-approval");
    await expect(approval).toContainText("5 keyframes for 5 shots");
    await approval.getByRole("button", { name: "Approve" }).click();
    await expect(panel.getByTestId("director-reply").last()).toContainText("Keyframe 1 is in the project", {
      timeout: 30_000,
    });

    // The storyboard: approve a keyframe per shot once they are in.
    await page.getByTestId("ws-storyboard").click();
    const shots = page.getByTestId("storyboard-shot");
    await expect(shots).toHaveCount(5);
    for (let index = 0; index < 5; index += 1) {
      const shot = shots.nth(index);
      await expect(shot).toHaveAttribute("data-status", "choose", { timeout: 30_000 });
      await shot.getByRole("button", { name: "Approve this keyframe" }).first().click();
      await expect(shot).toHaveAttribute("data-status", "approved");
    }
    await expect(page.getByTestId("storyboard-counts")).toContainText("5 approved");

    // Animate two from the storyboard, the rest through the Director.
    await shots.nth(0).getByTestId("shot-animate").click();
    await shots.nth(1).getByTestId("shot-animate").click();
    await input.fill("Animate the approved shots.");
    await input.press("Enter");
    const animate = panel.getByTestId("director-approval");
    await expect(animate).toContainText("3 clips for 3 shots");
    await animate.getByRole("button", { name: "Approve" }).click();
    for (let index = 0; index < 5; index += 1) {
      await expect(shots.nth(index)).toHaveAttribute("data-status", "done", { timeout: 30_000 });
    }
    await expect(shots.first().getByTestId("storyboard-clip")).toBeVisible();

    // Play it: five clips in storyboard order.
    await page.getByTestId("storyboard-play").click();
    const cut = page.getByTestId("rough-cut");
    await expect(cut.getByTestId("rough-cut-frame")).toHaveAttribute("data-kind", "clip");
    await expect(cut.getByTestId("rough-cut-position")).toContainText("1 of 5");
    await cut.getByRole("button", { name: "Next shot" }).click();
    await expect(cut.getByTestId("rough-cut-position")).toContainText("2 of 5");
    const first = await cut.getByTestId("rough-cut-frame").getAttribute("data-shot");
    expect(first).toBeTruthy();
  } finally {
    await page.goto("about:blank");
    await backend.stop();
  }
});
