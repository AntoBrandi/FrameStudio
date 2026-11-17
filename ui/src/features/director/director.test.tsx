import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { ApprovalCard, PromptCards, QuestionCard, ToolLine, UsagePopover } from "./cards";
import { DirectorPanel } from "./DirectorPanel";
import { blocksOf, type MessageOut, type SessionDetail, type ToolCallOut } from "./parts";
import { useDirectorStore } from "./store";

// M6.3: the Director panel and its cards.

function Wrap({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  const [router] = useState(() =>
    createRouter({
      routeTree: createRootRoute({ component: () => <>{children}</> }),
      history: createMemoryHistory({ initialEntries: ["/studio/p1"] }),
    }),
  );
  return (
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}

function toolCall(patch: Partial<ToolCallOut> = {}): ToolCallOut {
  return {
    id: "c1",
    call_id: "call_1",
    name: "read_brief",
    permission: "read",
    status: "done",
    arguments: {},
    result: { brief: "Rain." },
    error: null,
    images: [],
    estimate: null,
    cost_usd: 0,
    gpu_seconds: 0,
    created_at: "2026-11-16T10:00:00Z",
    finished_at: "2026-11-16T10:00:01Z",
    ...patch,
  } as ToolCallOut;
}

function message(patch: Partial<MessageOut> = {}): MessageOut {
  return {
    id: "m1",
    seq: 1,
    role: "assistant",
    kind: "assistant",
    parts: [{ type: "text", text: "Hello." }],
    model: "fake/fake-large",
    stop_reason: "end",
    usage: null,
    cost_usd: null,
    tool_calls: [],
    created_at: "2026-11-16T10:00:00Z",
    ...patch,
  } as MessageOut;
}

const USAGE = {
  tokens: { input_tokens: 12_000, output_tokens: 800, cache_read_tokens: 0, cache_write_tokens: 0 },
  llm_cost_usd: 0.064,
  generation_cost_usd: 0.02,
  gpu_seconds: 90,
  budget_usd: 2,
  budget_gpu_minutes: 30,
  remaining_usd: 1.916,
  remaining_gpu_minutes: 28.5,
};

function session(patch: Partial<SessionDetail> = {}): SessionDetail {
  return {
    id: "s1",
    project_id: "p1",
    title: "Plan scene one",
    model: "",
    effective_model: "anthropic/claude-opus-5-5",
    status: "idle",
    error: null,
    budget_usd: 2,
    budget_gpu_minutes: 30,
    auto_approve: false,
    usage: USAGE,
    waiting: 0,
    archived: false,
    created_at: "2026-11-16T10:00:00Z",
    updated_at: "2026-11-16T10:00:00Z",
    summary: "",
    messages: [],
    ...patch,
  } as SessionDetail;
}

const posted = (path: string) => requests.filter((r) => r.method === "POST" && r.path === path);

beforeEach(() => {
  useDirectorStore.setState({ active: {}, expanded: false, streaming: {} });
});

describe("reply text", () => {
  it("numbered lines become prompt cards", () => {
    expect(blocksOf("Here are two.\n1. A wide shot\n2) A close-up\n\nThen we animate.")).toEqual([
      { kind: "text", text: "Here are two." },
      {
        kind: "prompts",
        items: [
          { n: 1, text: "A wide shot" },
          { n: 2, text: "A close-up" },
        ],
      },
      { kind: "text", text: "Then we animate." },
    ]);
  });
});

describe("cards", () => {
  it("prompt cards copy, edit and run", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const onRun = vi.fn();
    render(<PromptCards items={[{ n: 1, text: "A wide shot of @maya" }]} onRun={onRun} />);
    await user.click(screen.getByRole("button", { name: "Copy prompt 1" }));
    expect(writeText).toHaveBeenCalledWith("A wide shot of @maya");
    await user.click(screen.getByRole("button", { name: "Edit prompt 1" }));
    const box = screen.getByRole("textbox", { name: "Prompt 1" });
    await user.clear(box);
    await user.type(box, "A close-up of @maya");
    await user.click(screen.getByRole("button", { name: "Done editing prompt 1" }));
    await user.click(screen.getByRole("button", { name: "Use prompt 1 in the composer" }));
    expect(onRun).toHaveBeenCalledWith("A close-up of @maya");
  });

  it("tool lines say what was done and open to the details", async () => {
    const user = userEvent.setup();
    render(
      <>
        <ToolLine call={toolCall()} />
        <ToolLine call={toolCall({ id: "c2", name: "get_asset", status: "error", error: "not_found: gone" })} />
      </>,
    );
    const [done, failed] = screen.getAllByTestId("director-tool");
    expect(done).toHaveTextContent("Read the brief");
    expect(done).toHaveTextContent("done");
    expect(failed).toHaveAttribute("data-status", "error");
    await user.click(within(failed!).getByText("Read an asset"));
    expect(failed).toHaveTextContent("not_found: gone");
  });

  it("approvals show the estimate and decide", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    const call = toolCall({
      name: "generate_image",
      permission: "spend",
      status: "approval",
      arguments: { prompt: "the diner in rain", model: "mock-cloud", count: 2 },
      result: null,
      estimate: { ok: true, problems: [], cost_usd: 0.02, summary: "2 images on Mock cloud", runtime: "api" },
    });
    const { rerender } = render(<ApprovalCard call={call} session={session()} onDecide={onDecide} />);
    const card = screen.getByTestId("director-approval");
    expect(card).toHaveTextContent("2 images on Mock cloud");
    expect(card).toHaveTextContent("the diner in rain");
    expect(screen.getByTestId("approval-estimate")).toHaveTextContent("$0.020");
    expect(card).toHaveTextContent("$1.92 · 29 min GPU");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    expect(onDecide).toHaveBeenCalledWith(true);
    expect(screen.getByRole("button", { name: "Decline" })).toBeDisabled();
    rerender(<ApprovalCard key="again" call={call} session={session()} onDecide={onDecide} />);
    await user.click(screen.getByRole("button", { name: "Decline" }));
    expect(onDecide).toHaveBeenLastCalledWith(false);
  });

  it("questions page through, take options and words, skip or submit", async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    const call = toolCall({
      name: "ask_user",
      status: "question",
      result: null,
      arguments: {
        title: "Before the keyframes",
        questions: [
          { question: "Which look?", options: ["Film noir", "Warm 1970s"] },
          { question: "Anything else?", options: [] },
        ],
      },
    });
    const { unmount } = render(<QuestionCard call={call} onAnswer={onAnswer} />);
    expect(screen.getByTestId("question-page")).toHaveTextContent("1 of 2");
    await user.click(screen.getByRole("radio", { name: "Warm 1970s" }));
    expect(screen.getByRole("radio", { name: "Warm 1970s" })).toHaveAttribute("aria-checked", "true");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("Anything else?")).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Your answer" }), "More rain");
    await user.click(screen.getByRole("button", { name: "Previous question" }));
    expect(screen.getByRole("radio", { name: "Warm 1970s" })).toHaveAttribute("aria-checked", "true");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(onAnswer).toHaveBeenCalledWith([
      { question: "Which look?", choices: ["Warm 1970s"], text: "" },
      { question: "Anything else?", choices: [], text: "More rain" },
    ]);
    unmount();
    render(<QuestionCard call={call} onAnswer={onAnswer} />);
    await user.click(screen.getByRole("button", { name: "Skip" }));
    expect(onAnswer).toHaveBeenLastCalledWith(null);
  });

  it("usage shows tokens, cost and GPU time, and edits the budget", async () => {
    const user = userEvent.setup();
    const onPatch = vi.fn();
    render(<UsagePopover session={session()} onPatch={onPatch} />);
    await user.click(screen.getByTestId("director-usage"));
    const facts = await screen.findByTestId("usage-facts");
    expect(facts).toHaveTextContent("12.0k in · 800 out");
    expect(facts).toHaveTextContent("$0.064");
    expect(facts).toHaveTextContent("$0.020");
    expect(facts).toHaveTextContent("1.5 min"); // 90 s of GPU
    const budget = screen.getByRole("spinbutton", { name: "Budget (US$)" });
    await user.clear(budget);
    await user.type(budget, "5");
    await user.tab();
    expect(onPatch).toHaveBeenCalledWith({ budget_usd: 5 });
    await user.click(screen.getByRole("checkbox", { name: /Approve within budget/ }));
    expect(onPatch).toHaveBeenLastCalledWith({ auto_approve: true });
  });
});

describe("the panel", () => {
  it("shows a session with reasoning, tools, results and cards, and acts on them", async () => {
    const user = userEvent.setup();
    const detail = session({
      status: "waiting",
      waiting: 1,
      messages: [
        message({ id: "u1", role: "user", kind: "user", parts: [{ type: "text", text: "Plan it." }] }),
        message({
          id: "a1",
          seq: 2,
          parts: [
            { type: "reasoning", text: "Brief first." },
            { type: "text", text: "1. Rain on the neon sign" },
          ],
          tool_calls: [
            toolCall({
              id: "g1",
              name: "generate_image",
              permission: "spend",
              result: { model: "mock", generations: [{ id: "gen1", job_id: "j1", status: "queued" }] },
            }),
            toolCall({
              id: "q1",
              name: "generate_image",
              permission: "spend",
              status: "approval",
              result: null,
              arguments: { prompt: "a second take" },
              estimate: { ok: true, problems: [], cost_usd: 0.01, summary: "1 image on Mock cloud" },
            }),
          ],
        }),
      ],
    });
    mockApi({
      "GET /api/director/sessions": [detail],
      "GET /api/director/sessions/s1": detail,
      "GET /api/generations/gen1": {
        id: "gen1",
        status: "succeeded",
        job_id: "j1",
        prompt: "rain",
        asset: { id: "a9", thumb_url: "/api/assets/a9/thumb" },
      },
      "POST /api/director/sessions/s1/calls/q1/approve": { ...detail, status: "running", waiting: 0 },
      "GET /api/llm": { providers: [], tasks: [] },
    });
    const onUsePrompt = vi.fn();
    render(
      <Wrap>
        <DirectorPanel projectId="p1" onClose={() => undefined} onUsePrompt={onUsePrompt} />
      </Wrap>,
    );
    expect(await screen.findByTestId("director-model")).toHaveTextContent("anthropic/claude-opus-5-5");
    expect(screen.getByRole("tab", { name: /Plan scene one/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("director-user")).toHaveTextContent("Plan it.");
    expect(screen.getByTestId("director-reasoning")).toHaveTextContent("Brief first.");
    // The generation's result arrives with its picture.
    await waitFor(() => expect(screen.getByTestId("director-result")).toHaveAttribute("data-status", "succeeded"));
    await user.click(screen.getByRole("button", { name: "Use prompt 1 in the composer" }));
    expect(onUsePrompt).toHaveBeenCalledWith("Rain on the neon sign");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(posted("/api/director/sessions/s1/calls/q1/approve")[0]?.body).toEqual({ approve: true }),
    );
    // Streaming text shows while a turn runs.
    mockApi({ "GET /api/director/sessions/s1": { ...detail, status: "running", waiting: 0 } });
    act(() => useDirectorStore.getState().append("s1", "Working on it"));
    expect(await screen.findByTestId("director-working")).toHaveTextContent("Working on it");
  });

  it("starts a session on the first message and sends pictures with it", async () => {
    const user = userEvent.setup();
    const made = session({ id: "s2", title: "", messages: [] });
    mockApi({
      "GET /api/director/sessions": [],
      "GET /api/llm": { providers: [], tasks: [{ task: "director", choice: "", effective: "fake/fake-large" }] },
      "POST /api/director/sessions": new Response(JSON.stringify(made), { status: 201 }),
      "POST /api/director/sessions/s2/messages": { ...made, status: "running" },
      "GET /api/director/sessions/s2": made,
    });
    render(
      <Wrap>
        <DirectorPanel projectId="p1" onClose={() => undefined} />
      </Wrap>,
    );
    const empty = await screen.findByTestId("director-empty");
    await waitFor(() => expect(empty).toHaveTextContent("It answers with fake/fake-large."));
    await user.type(screen.getByTestId("director-input"), "Plan scene one{Enter}");
    await waitFor(() => expect(posted("/api/director/sessions/s2/messages")).toHaveLength(1));
    expect(posted("/api/director/sessions")[0]?.body).toEqual({ project_id: "p1" });
    expect(posted("/api/director/sessions/s2/messages")[0]?.body).toEqual({ text: "Plan scene one", asset_ids: [] });
    expect(useDirectorStore.getState().active.p1).toBe("s2");
    expect(screen.getByTestId("director-input")).toHaveValue("");
  });

  it("expands to the full window and closes sessions into history", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/director/sessions": [session()],
      "GET /api/director/sessions/s1": session(),
      "PATCH /api/director/sessions/s1": session({ archived: true }),
      "GET /api/llm": { providers: [], tasks: [] },
    });
    render(
      <Wrap>
        <DirectorPanel projectId="p1" onClose={() => undefined} />
      </Wrap>,
    );
    const panel = await screen.findByTestId("director-panel");
    await user.click(screen.getByRole("button", { name: "Fill the window" }));
    expect(panel).toHaveAttribute("data-expanded", "true");
    await user.click(await screen.findByRole("button", { name: "Close Plan scene one" }));
    await waitFor(() => expect(requests.find((r) => r.method === "PATCH")?.body).toEqual({ archived: true }));
  });

  it("picks a skill from the menu and shows it on the message", async () => {
    const user = userEvent.setup();
    const detail = session({
      messages: [
        message({
          id: "u1",
          role: "user",
          kind: "user",
          parts: [
            { type: "skill", name: "trailer" },
            { type: "text", text: "/trailer 30 seconds" },
          ],
        }),
      ],
    });
    mockApi({
      "GET /api/director/sessions": [detail],
      "GET /api/director/sessions/s1": detail,
      "GET /api/llm": { providers: [], tasks: [] },
      "GET /api/director/skills": {
        folder: "/data/skills",
        skills: [
          {
            name: "trailer",
            title: "Trailer",
            description: "Plan a trailer.",
            inputs: [],
            tools: null,
            source: "bundled",
            body: "x",
          },
          { name: "my-pass", title: "Pass", description: "Mine.", inputs: [], tools: null, source: "user", body: "x" },
        ],
        problems: [{ file: "/data/skills/broken.md", problems: ["the instructions are empty"] }],
      },
    });
    render(
      <Wrap>
        <DirectorPanel projectId="p1" onClose={() => undefined} />
      </Wrap>,
    );
    expect(await screen.findByTestId("director-skill-chip")).toHaveTextContent("Skill: /trailer");
    const input = screen.getByTestId("director-input");
    await user.type(input, "a short one");
    await user.click(screen.getByTestId("director-skills"));
    expect(await screen.findByTestId("director-skill-problems")).toHaveTextContent("broken.md");
    expect(screen.getAllByTestId("director-skill")[1]).toHaveTextContent("yours");
    await user.click(screen.getAllByTestId("director-skill")[0]!);
    expect(input).toHaveValue("/trailer a short one");
  });
});
