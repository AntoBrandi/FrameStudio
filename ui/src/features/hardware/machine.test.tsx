import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { makeQueryClient } from "@/app/App";
import { mockApi, requests } from "@/test/api-mock";
import { type HardwareProfile, MachineSection } from "./MachineSection";

// M3.1: Settings › Machine shows the profile and lets the tier be set by hand.

const TIERS = ["cpu", "6gb", "8gb", "12gb", "16gb", "24gb", "32gb+"];

function profile(patch: Partial<HardwareProfile> = {}): HardwareProfile {
  const gpu = {
    vendor: "nvidia" as const,
    name: "NVIDIA GeForce RTX 2070",
    vram_gb: 8,
    compute_capability: "7.5",
    fp8: false,
    driver: "470.256.02",
    discrete: true,
  };
  return {
    accelerator: "cuda",
    gpu,
    gpus: [gpu, { ...gpu, vendor: "amd", name: "AMD Radeon Graphics", vram_gb: 0.5, discrete: false }],
    vram_gb: 8,
    unified_memory: false,
    ram_gb: 16,
    disk_free_gb: 90,
    os: "linux",
    os_version: "Ubuntu 20.04",
    arch: "x86_64",
    wsl: false,
    driver_ok: false,
    notes: [
      "The NVIDIA driver 470.256.02 is older than 525.60.13; local models need a newer driver to run on the GPU.",
    ],
    detected_tier: "8gb",
    tier: "8gb",
    tier_overridden: false,
    tags: ["8gb"],
    source: "old-driver-rtx2070-8gb",
    ...patch,
  } as HardwareProfile;
}

function Harness() {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <MachineSection />
    </QueryClientProvider>
  );
}

describe("machine section", () => {
  it("shows the GPU, its tier and what holds it back", async () => {
    mockApi({ "GET /api/hardware": { profile: profile(), tiers: TIERS, simulated: true } });
    render(<Harness />);
    expect(await screen.findByTestId("machine-gpu")).toHaveTextContent("NVIDIA GeForce RTX 2070");
    expect(screen.getByTestId("machine-tier")).toHaveTextContent("8 GB GPU");
    const machine = screen.getByTestId("machine");
    expect(machine).toHaveTextContent("NVIDIA CUDA");
    expect(machine).toHaveTextContent("8 GB · compute 7.5");
    expect(machine).toHaveTextContent("AMD Radeon Graphics (not used)");
    expect(machine).toHaveTextContent("90 GB free for models");
    expect(machine).toHaveTextContent("Simulated: old-driver-rtx2070-8gb");
    expect(screen.getByTestId("machine-notes")).toHaveTextContent("older than 525.60.13");
    expect(screen.getByTestId("machine-tier-select")).toHaveValue("auto");
    expect(screen.getByRole("option", { name: "Automatic (8 GB GPU)" })).toBeInTheDocument();
  });

  it("sets the tier by hand", async () => {
    let current = profile();
    mockApi({
      "GET /api/hardware": () => ({ profile: current, tiers: TIERS, simulated: false }),
      "PATCH /api/settings": () => {
        current = profile({ tier: "12gb", tier_overridden: true, tags: ["12gb"] });
        return {};
      },
    });
    const user = userEvent.setup();
    render(<Harness />);
    await user.selectOptions(await screen.findByTestId("machine-tier-select"), "12gb");
    await waitFor(() => expect(screen.getByTestId("machine-tier")).toHaveTextContent("12 GB GPU"));
    expect(screen.getByTestId("machine")).toHaveTextContent("(set by hand; detected as 8 GB GPU)");
    expect(requests.find((r) => r.method === "PATCH")?.body).toEqual({ hardware_tier: "12gb" });
  });

  it("an Apple machine shows its unified memory", async () => {
    mockApi({
      "GET /api/hardware": {
        profile: profile({
          accelerator: "mps",
          gpu: {
            vendor: "apple",
            name: "Apple M3 Max",
            vram_gb: 0,
            compute_capability: null,
            fp8: false,
            driver: null,
            discrete: false,
          },
          gpus: [],
          unified_memory: true,
          vram_gb: 36,
          notes: [],
          driver_ok: null,
          detected_tier: "apple-32gb",
          tier: "apple-32gb",
          tags: ["apple-32gb", "apple-unified"],
        }),
        tiers: TIERS,
        simulated: false,
      },
    });
    render(<Harness />);
    expect(await screen.findByTestId("machine-tier")).toHaveTextContent("Apple, 32 GB");
    expect(screen.getByTestId("machine")).toHaveTextContent("Apple Metal");
    expect(screen.getByTestId("machine")).toHaveTextContent("36 GB unified");
    expect(screen.queryByTestId("machine-notes")).not.toBeInTheDocument();
  });
});
