import { describe, expect, it } from "vitest";
import type { AssetOut } from "@/api/client";
import { finisherFor, isLocalDraft } from "./handoffs";
import type { ModelOut } from "./params";

// M3.6: a clip a local model drafted is finished on a hosted model that
// starts from a picture (connected first, Seedance before others).

type Model = Pick<ModelOut, "id" | "runtime" | "modes" | "capabilities" | "available" | "provider" | "name" | "params">;

const model = (patch: Partial<Model>): Model => ({
  id: "m",
  runtime: "api",
  modes: ["video"],
  capabilities: ["text_to_video", "image_to_video"],
  available: true,
  provider: "fal",
  name: "M",
  params: {},
  ...patch,
});

describe("finish hand-off", () => {
  const wan = model({ id: "wan2.2-ti2v-5b", runtime: "local", provider: "comfyui", name: "Wan 2.2 5B (local)" });
  const seedance = model({ id: "seedance-2-0", provider: "byteplus", name: "Seedance 2.0", available: false });
  const falClip = model({ id: "fal-clip", provider: "fal", name: "A fal clip model" });
  const textOnly = model({ id: "t2v", provider: "byteplus", name: "Text only", capabilities: ["text_to_video"] });
  const still = model({ id: "nano", provider: "google", name: "Nano", modes: ["image"] });

  it("prefers a connected model, then Seedance", () => {
    expect(finisherFor([wan, seedance, falClip, textOnly, still])?.id).toBe("fal-clip");
    expect(finisherFor([wan, { ...seedance, available: true }, falClip])?.id).toBe("seedance-2-0");
    expect(finisherFor([wan, seedance])?.id).toBe("seedance-2-0"); // shown, with how to connect it
    expect(finisherFor([wan, textOnly, still])).toBeNull();
  });

  it("offers Finish on clips a local model made", () => {
    const clip = { kind: "video", generation: { model_id: "wan2.2-ti2v-5b" } } as unknown as AssetOut;
    expect(isLocalDraft(clip, [wan, seedance])).toBe(true);
    expect(isLocalDraft({ ...clip, kind: "image" } as AssetOut, [wan])).toBe(false);
    const hosted = { kind: "video", generation: { model_id: "seedance-2-0" } } as unknown as AssetOut;
    expect(isLocalDraft(hosted, [wan, seedance])).toBe(false);
  });
});
