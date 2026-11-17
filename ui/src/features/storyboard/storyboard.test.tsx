import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { GenerationOut } from "@/api/client";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { roughCut, type Shot, type Storyboard } from "./api";
import { RoughCut } from "./RoughCut";
import { StoryboardView } from "./Storyboard";

// M6.5: the storyboard view and its rough cut.

function Wrap({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function generation(id: string, patch: Partial<GenerationOut> = {}): GenerationOut {
  return {
    id,
    status: "succeeded",
    mode: "image",
    shot_role: "keyframe",
    job_id: `j-${id}`,
    asset: { id: `a-${id}`, kind: "image", url: `/api/assets/a-${id}/file`, thumb_url: `/api/assets/a-${id}/thumb` },
    ...patch,
  } as GenerationOut;
}

function shot(id: string, patch: Partial<Shot> = {}): Shot {
  return {
    id,
    project_id: "p1",
    folder_id: null,
    title: `Shot ${id}`,
    prompt: `prompt ${id}`,
    prompt_tokens: [],
    spec: null,
    video_model: "mock",
    video_params: {},
    keyframe_model: "mock",
    keyframe_params: {},
    keyframe_id: null,
    end_frame_id: null,
    continues_from: null,
    status: "planned",
    keyframes: [],
    clips: [],
    checks: {},
    archived: false,
    scene_id: "sc1",
    position: 0,
    notes: "",
    duration: null,
    created_at: "2026-11-16T10:00:00Z",
    updated_at: "2026-11-16T10:00:00Z",
    ...patch,
  } as Shot;
}

function board(shots: Shot[][]): Storyboard {
  return {
    project_id: "p1",
    scenes: shots.map((list, index) => ({
      id: `sc${index + 1}`,
      position: index,
      title: `Scene ${index + 1}`,
      summary: "",
      shots: list,
    })),
    unplaced: [],
    updated_at: null,
  } as Storyboard;
}

const posted = (path: string) => requests.filter((r) => r.method === "POST" && r.path === path);

describe("rough cut", () => {
  it("plays clips, else approved keyframes as stills, in storyboard order", () => {
    const done = shot("s1", {
      status: "done",
      keyframe_id: "a-k1",
      clips: [
        generation("c0", { mode: "video", shot_role: "clip", status: "failed", asset: null }),
        generation("c1", { mode: "video", shot_role: "clip" }),
      ],
    });
    const approved = shot("s2", { status: "approved", keyframe_id: "a-k2", duration: 5 });
    const planned = shot("s3");
    const items = roughCut(board([[done, approved], [planned]]));
    expect(items.map((i) => [i.number, i.kind, i.url, i.seconds])).toEqual([
      ["1.1", "clip", "/api/assets/a-c1/file", 0],
      ["1.2", "still", "/api/assets/a-k2/file", 5],
    ]);
  });

  it("stills advance on their own, and the controls step through", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const items = roughCut(
      board([
        [
          shot("s1", { status: "approved", keyframe_id: "k1", duration: 1 }),
          shot("s2", { status: "approved", keyframe_id: "k2", duration: 1 }),
        ],
      ]),
    );
    render(<RoughCut items={items} open onOpenChange={() => undefined} />);
    const frame = screen.getByTestId("rough-cut-frame");
    expect(frame).toHaveAttribute("data-shot", "s1");
    await act(async () => {
      vi.advanceTimersByTime(1300);
    });
    await waitFor(() => expect(screen.getByTestId("rough-cut-frame")).toHaveAttribute("data-shot", "s2"));
    expect(screen.getByTestId("rough-cut-position")).toHaveTextContent("2 of 2");
    vi.useRealTimers();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Previous shot" }));
    expect(screen.getByTestId("rough-cut-frame")).toHaveAttribute("data-shot", "s1");
  });
});

describe("storyboard view", () => {
  it("shows scenes and shots, approves and rejects keyframes, and edits prompts", async () => {
    const user = userEvent.setup();
    const choosing = shot("s1", {
      status: "choose",
      keyframes: [generation("k1"), generation("k2"), generation("k3", { status: "running", asset: null })],
      notes: "She hesitates.",
    });
    mockApi({
      "GET /api/projects/p1/storyboard": board([[choosing, shot("s2", { duration: 4 })]]),
      "POST /api/shots/s1/approve": { ...choosing, status: "approved", keyframe_id: "a-k1" },
      "POST /api/shots/s1/reject": choosing,
      "PATCH /api/shots/s1": choosing,
      "POST /api/projects/p1/storyboard/keyframes": { shot_ids: ["s2"], generations: [], problems: [] },
    });
    render(
      <Wrap>
        <StoryboardView projectId="p1" onOpenDirector={() => undefined} />
      </Wrap>,
    );
    const cards = await screen.findAllByTestId("storyboard-shot");
    expect(screen.getByTestId("storyboard-counts")).toHaveTextContent("1 scenes · 2 shots · 1 planned · 0 approved");
    const first = cards[0]!;
    expect(first).toHaveAttribute("data-status", "choose");
    expect(within(first).getAllByTestId("storyboard-keyframe")).toHaveLength(2);
    expect(first).toHaveTextContent("She hesitates.");
    await user.click(within(first).getAllByRole("button", { name: "Approve this keyframe" })[0]!);
    await waitFor(() => expect(posted("/api/shots/s1/approve")[0]?.body).toEqual({ asset_id: "a-k1" }));
    await user.click(within(first).getAllByRole("button", { name: "Reject this keyframe" })[1]!);
    await waitFor(() => expect(posted("/api/shots/s1/reject")[0]?.body).toEqual({ asset_id: "a-k2" }));
    await user.click(within(first).getByRole("button", { name: "Prompt of Shot s1" }));
    const box = within(first).getByRole("textbox", { name: "Prompt of Shot s1" });
    await user.clear(box);
    await user.type(box, "a new prompt");
    await user.tab();
    await waitFor(() =>
      expect(requests.find((r) => r.method === "PATCH" && r.path === "/api/shots/s1")?.body).toEqual({
        prompt: "a new prompt",
      }),
    );
    // A planned shot gets its own keyframe.
    await user.click(within(cards[1]!).getByTestId("shot-keyframes"));
    await waitFor(() =>
      expect(posted("/api/projects/p1/storyboard/keyframes")[0]?.body).toEqual({ count: 1, shot_ids: ["s2"] }),
    );
  });

  it("prices a batch before starting it", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/projects/p1/storyboard": board([[shot("s1"), shot("s2")]]),
      "POST /api/projects/p1/storyboard/keyframes/estimate": {
        ok: true,
        problems: [],
        shot_ids: ["s1", "s2"],
        generations: 4,
        cost_usd: 0.04,
        gpu_seconds: null,
        seconds: 2,
        summary: "4 keyframes for 2 shots",
      },
      "POST /api/projects/p1/storyboard/keyframes": { shot_ids: ["s1", "s2"], generations: [], problems: [] },
      "POST /api/projects/p1/storyboard/animate/estimate": {
        ok: false,
        problems: ["No shots are ready for clips."],
        shot_ids: [],
        generations: 0,
        cost_usd: null,
        gpu_seconds: null,
        seconds: null,
        summary: "Nothing to do",
      },
    });
    render(
      <Wrap>
        <StoryboardView projectId="p1" onOpenDirector={() => undefined} />
      </Wrap>,
    );
    await user.click(await screen.findByTestId("storyboard-keyframes"));
    const confirm = await screen.findByTestId("storyboard-keyframes-confirm");
    await user.selectOptions(within(confirm).getByRole("combobox"), "2");
    await waitFor(() => expect(confirm).toHaveTextContent("4 keyframes for 2 shots"));
    expect(confirm).toHaveTextContent("$0.040 · ~2 s");
    await user.click(within(confirm).getByRole("button", { name: "Start" }));
    await waitFor(() =>
      expect(posted("/api/projects/p1/storyboard/keyframes")[0]?.body).toEqual({ count: 2, shot_ids: [] }),
    );
    await user.click(screen.getByTestId("storyboard-animate"));
    const refused = await screen.findByTestId("storyboard-animate-confirm");
    await waitFor(() => expect(refused).toHaveTextContent("No shots are ready for clips."));
    expect(within(refused).getByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByTestId("storyboard-play")).toBeDisabled();
  });

  it("without a shot list, it sends you to the Director", async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    mockApi({ "GET /api/projects/p1/storyboard": board([]) });
    render(
      <Wrap>
        <StoryboardView projectId="p1" onOpenDirector={open} />
      </Wrap>,
    );
    await user.click(await screen.findByRole("button", { name: "Ask the Director" }));
    expect(open).toHaveBeenCalled();
  });
});
