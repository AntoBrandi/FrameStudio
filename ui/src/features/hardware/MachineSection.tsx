import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { AlertTriangle, Cpu, RefreshCw } from "lucide-react";
import { useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { $api, type AppSettings, fetchClient, type Schemas } from "@/api/client";
import { SETTINGS_KEY } from "@/api/events";
import { Button } from "@/components/ui/button";
import { inputClass } from "@/components/ui/misc";
import { cn } from "@/lib/utils";
import { LocalEngines } from "@/features/engines/LocalEngine";
import { RECOMMENDATIONS_KEY, Recommendations } from "./Recommendations";

export type HardwareProfile = Schemas["HardwareProfile"];
export const HARDWARE_KEY = ["get", "/api/hardware"] as const;

/** "6 GB" or "36 GB unified". */
export function memoryLabel(profile: HardwareProfile, t: TFunction): string {
  return profile.unified_memory
    ? t("machine.unified", { gb: profile.vram_gb })
    : t("machine.gb", { gb: profile.gpu?.vram_gb ?? profile.vram_gb });
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] gap-3 text-sm">
      <dt className="font-mono text-[11px] uppercase tracking-wider text-muted">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  );
}

/** Settings › Machine (M3.1): what the local models will run on, and the tier
 * they are chosen for (detected, or set by hand). */
export function MachineSection() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data } = $api.useQuery("get", "/api/hardware");
  const patch = $api.useMutation("patch", "/api/settings");
  const [reading, setReading] = useState(false);
  const navigate = useNavigate();
  if (!data) return null;
  const { profile, tiers } = data;
  const gpu = profile.gpu;

  async function readAgain() {
    setReading(true);
    const { data: fresh } = await fetchClient.GET("/api/hardware", { params: { query: { refresh: true } } });
    setReading(false);
    if (fresh) queryClient.setQueryData(HARDWARE_KEY, fresh);
  }

  function setTier(value: string) {
    const body = { hardware_tier: value as AppSettings["hardware_tier"] };
    queryClient.setQueryData<AppSettings>(SETTINGS_KEY, (old) => (old ? { ...old, ...body } : old));
    patch.mutate(
      { body },
      {
        onSettled: () => {
          void queryClient.invalidateQueries({ queryKey: HARDWARE_KEY });
          void queryClient.invalidateQueries({ queryKey: RECOMMENDATIONS_KEY });
        },
      },
    );
  }

  return (
    <div className="flex flex-col gap-4" data-testid="machine">
      <div className="flex flex-wrap items-center gap-3">
        <Cpu className="size-5 text-tungsten" aria-hidden />
        <span className="font-medium" data-testid="machine-gpu">
          {gpu ? gpu.name : t("machine.noGpu")}
        </span>
        <span
          className="rounded-full bg-tungsten-soft px-2.5 py-0.5 font-mono text-xs text-ink"
          data-testid="machine-tier"
          title={t("machine.tierHint")}
        >
          {t(`machine.tiers.${profile.tier}`)}
        </span>
        {profile.tier_overridden ? (
          <span className="text-xs text-muted">
            {t("machine.detectedAs", { tier: t(`machine.tiers.${profile.detected_tier}`) })}
          </span>
        ) : null}
        {data.simulated ? (
          <span className="rounded-full border border-daylight/60 px-2 py-px text-[11px] text-daylight">
            {t("machine.simulated", { name: profile.source })}
          </span>
        ) : null}
        <Button
          variant="ghost"
          size="sm"
          className="ml-auto"
          onClick={() => void readAgain()}
          disabled={reading}
          data-testid="machine-refresh"
        >
          <RefreshCw className={cn(reading && "animate-spin")} />
          {t("machine.readAgain")}
        </Button>
      </div>
      <dl className="flex flex-col gap-2">
        <Row label={t("machine.accelerator")}>{t(`machine.accelerators.${profile.accelerator}`)}</Row>
        {gpu ? (
          <Row label={t("machine.gpuMemory")}>
            {memoryLabel(profile, t)}
            {gpu.compute_capability ? ` · ${t("machine.compute", { cc: gpu.compute_capability })}` : ""}
            {gpu.fp8 ? ` · ${t("machine.fp8")}` : ""}
          </Row>
        ) : null}
        {gpu?.driver ? (
          <Row label={t("machine.driver")}>
            <span className={cn(profile.driver_ok === false && "text-danger")}>{gpu.driver}</span>
          </Row>
        ) : null}
        {profile.gpus.filter((g) => g.name !== gpu?.name).length ? (
          <Row label={t("machine.otherGpus")}>
            {profile.gpus
              .filter((g) => g.name !== gpu?.name)
              .map((g) => g.name)
              .join(", ")}{" "}
            <span className="text-muted">{t("machine.unused")}</span>
          </Row>
        ) : null}
        <Row label={t("machine.ram")}>{t("machine.gb", { gb: profile.ram_gb })}</Row>
        <Row label={t("machine.disk")}>{t("machine.diskFree", { gb: profile.disk_free_gb })}</Row>
        <Row label={t("machine.system")}>
          {profile.os_version || profile.os} ({profile.arch}){profile.wsl ? ` · ${t("machine.wsl")}` : ""}
        </Row>
      </dl>
      {profile.notes.length ? (
        <ul className="flex flex-col gap-1" data-testid="machine-notes">
          {profile.notes.map((note) => (
            <li key={note} className="flex items-start gap-2 text-sm text-tungsten">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
              {note}
            </li>
          ))}
        </ul>
      ) : null}
      <label className="flex flex-wrap items-center gap-3 text-sm">
        <span>{t("machine.tierLabel")}</span>
        <select
          className={cn(inputClass, "w-auto")}
          value={profile.tier_overridden ? profile.tier : "auto"}
          onChange={(e) => setTier(e.target.value)}
          data-testid="machine-tier-select"
        >
          <option value="auto">{t("machine.automatic", { tier: t(`machine.tiers.${profile.detected_tier}`) })}</option>
          {tiers.map((tier) => (
            <option key={tier} value={tier}>
              {t(`machine.tiers.${tier}`)}
            </option>
          ))}
        </select>
      </label>
      <p className="text-xs text-muted">{t("machine.tierHelp")}</p>
      <Button
        variant="outline"
        size="sm"
        className="w-fit"
        onClick={() => void navigate({ to: "/setup" })}
        data-testid="setup-again"
      >
        {t("wizard.again")}
      </Button>
      <div className="border-t border-line pt-4">
        <LocalEngines />
      </div>
      <div className="border-t border-line pt-4">
        <Recommendations />
      </div>
    </div>
  );
}
