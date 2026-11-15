import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { Schemas } from "@/api/client";
import { makeQueryClient } from "@/app/App";
import { gigabytes, Recommendations } from "./Recommendations";

// M3.2: what setup preselects, how each model fits, and what to connect.

type ModelChoice = Schemas["ModelChoice"];

function choice(id: string, name: string, rating: Schemas["Fit"]["rating"], commercial = "yes"): ModelChoice {
  const variant = {
    variant_id: "gguf-q4_k_m",
    label: "GGUF Q4_K_M",
    fit: { rating, engine: "comfyui", on_cpu: false, reason: `${name} reason` },
    bytes: 9_820_000_000,
    curated: rating === "fits",
    verified_on: [],
    estimate: null,
  } as ModelChoice["variant"];
  return {
    model_id: id,
    name,
    kind: "image",
    use: "",
    license_id: commercial === "yes" ? "apache-2.0" : "flux-dev-non-commercial",
    license: {
      name: commercial === "yes" ? "Apache 2.0" : "FLUX [dev] Non-Commercial License",
      commercial: commercial as "yes" | "no",
      accept: commercial !== "yes",
      notes: null,
      url: "https://example.com/license",
    },
    variant,
    variants: [variant],
  };
}

const ADVICE: Schemas["Recommendation"] = {
  tier: "6gb",
  mode: "hybrid",
  packs: [
    {
      id: "image-starter",
      name: "Image starter",
      description: "Fast stills and keyframes",
      covers: ["stills"],
      rating: "fits",
      preselected: true,
      bytes: 9_820_000_000,
      models: [choice("z-image-turbo", "Z-Image Turbo", "fits")],
      alternatives: [],
    },
    {
      id: "image-quality",
      name: "Image quality",
      description: "Edits",
      covers: ["edits"],
      rating: "fits",
      preselected: false,
      bytes: 8_570_000_000,
      models: [choice("flux2-klein-4b", "FLUX.2 [klein] 4B", "fits")],
      alternatives: [choice("flux2-dev", "FLUX.2 [dev]", "wont_fit", "no")],
    },
  ],
  selected_bytes: 10_490_000_000,
  disk_free_gb: 755,
  disk_ok: true,
  covers: { stills: "local", edits: "api", video: "api", tools: "local", director: "api" },
  providers: [
    { id: "llm", reason: "For the Director.", recommended: true },
    { id: "fal", reason: "More models.", recommended: false },
  ],
  notes: ["A note."],
};

function Harness({ advice }: { advice: Schemas["Recommendation"] }) {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <Recommendations data={advice} />
    </QueryClientProvider>
  );
}

describe("recommendations", () => {
  it("shows the packs, how they fit and what to connect", () => {
    render(<Harness advice={ADVICE} />);
    expect(screen.getByTestId("setup-mode")).toHaveTextContent("Stills run here");
    const [starter, quality] = screen.getAllByTestId("pack");
    expect(starter).toHaveAttribute("data-preselected", "true");
    expect(starter).toHaveTextContent("Z-Image Turbo");
    expect(starter).toHaveTextContent("9.8 GB");
    expect(within(starter!).getAllByText("Fits")).toHaveLength(2); // the pack and its model
    expect(quality).toHaveAttribute("data-preselected", "false");
    expect(quality).toHaveTextContent("1 more option");
    expect(quality).toHaveTextContent("FLUX [dev] Non-Commercial License: not for commercial use");
    expect(screen.getByTestId("setup-total")).toHaveTextContent("Preselected: 10 GB to download, 755 GB free.");
    expect(screen.getByText("A language model (Claude, OpenAI or Gemini)")).toBeInTheDocument();
    expect(screen.queryByText("fal.ai")).not.toBeInTheDocument(); // optional, not listed
  });

  it("rounds sizes for people", () => {
    expect(gigabytes(670_000_000)).toBe("0.7 GB");
    expect(gigabytes(41_943_040)).toBe("42 MB");
    expect(gigabytes(0)).toBe("0 MB");
    expect(gigabytes(49_400_000_000)).toBe("49 GB");
  });
});
