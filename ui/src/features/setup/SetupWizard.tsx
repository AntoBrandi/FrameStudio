import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { AlertTriangle, Check, CheckCircle2, Cloud, Cpu, Download, Layers, Sparkles, XCircle } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { $api, type AppSettings, errorMessage, fetchClient, type Schemas } from "@/api/client";
import { refresh, SETTINGS_KEY } from "@/api/events";
import { useEventsBridge } from "@/app/AppShell";
import { Button } from "@/components/ui/button";
import { inputClass, Progress } from "@/components/ui/misc";
import { CONNECTIONS_KEY, ConnectionCard } from "@/features/connections/ConnectionsSection";
import { HARDWARE_KEY, memoryLabel } from "@/features/hardware/MachineSection";
import { FitBadge, gigabytes, RECOMMENDATIONS_KEY } from "@/features/hardware/Recommendations";
import { useJobs } from "@/features/jobs/JobTray";
import { TimeChip, VerifiedBadge } from "@/features/local-models/VariantFacts";
import { durationText } from "@/lib/duration";
import { cn } from "@/lib/utils";

type Recommendation = Schemas["Recommendation"];
type PackChoice = Schemas["PackChoice"];
type Mode = Recommendation["mode"];
type StepId = "welcome" | "machine" | "mode" | "models" | "connect" | "download" | "first";

/** Engines FrameStudio runs today (the backend's ENGINES_READY). */
const READY_ENGINES = new Set(["comfyui", "sdcpp", "llamacpp"]);
/** Providers in the order setup offers them: language models, then Google, then BytePlus. */
const PROVIDER_ORDER = ["openai", "anthropic", "google", "byteplus", "fal"];

/** The steps for a mode and a selection: hosted-only skips the models, and
 * nothing chosen skips the downloads. */
export function stepsFor(mode: Mode, packs: number): StepId[] {
  const steps: StepId[] = ["welcome", "machine", "mode"];
  if (mode !== "api_first") steps.push("models");
  steps.push("connect");
  if (mode !== "api_first" && packs > 0) steps.push("download");
  steps.push("first");
  return steps;
}

/** A pack FrameStudio can install today: every model's variant runs on an engine it has. */
export function packReady(pack: PackChoice): boolean {
  return pack.models.length > 0 && pack.models.every((m) => READY_ENGINES.has(m.variant.fit.engine ?? "comfyui"));
}

type RouteOption = Schemas["RouteOption"];

/** The model setup's first image is made with: Auto's order (by rank), the
 * first that can run now, leaving out the test doubles. */
export function firstImageModel(options: RouteOption[]): RouteOption | null {
  return options.find((o) => o.available && o.misfit === null && o.rank !== null && !o.test_double) ?? null;
}

/** The full-screen frame of the wizard (no app chrome), with live events. */
export function SetupLayout() {
  useEventsBridge();
  return (
    <div className="h-full overflow-auto bg-stage">
      <SetupWizard />
    </div>
  );
}

function Shell({
  step,
  steps,
  aside,
  children,
}: {
  step: StepId;
  steps: StepId[];
  aside?: ReactNode;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const index = steps.indexOf(step);
  return (
    <div className="mx-auto grid min-h-full max-w-5xl grid-cols-1 gap-8 px-4 py-10 md:grid-cols-[13rem_minmax(0,1fr)]">
      <nav aria-label={t("wizard.steps")} className="flex flex-col gap-1" data-testid="setup-steps">
        <span className="mb-2 font-display text-xl font-semibold">FrameStudio</span>
        {steps.map((id, i) => (
          <span
            key={id}
            className={cn(
              "flex items-center gap-2 rounded-md px-2 py-1 text-sm",
              i === index ? "bg-raised font-medium text-ink" : i < index ? "text-ink" : "text-muted",
            )}
            aria-current={i === index ? "step" : undefined}
          >
            <span
              className={cn(
                "inline-flex size-5 items-center justify-center rounded-full border font-mono text-[10px]",
                i < index ? "border-ok bg-ok text-stage" : i === index ? "border-ink" : "border-line",
              )}
            >
              {i < index ? <Check className="size-3" aria-hidden /> : i + 1}
            </span>
            {t(`wizard.step.${id}`)}
          </span>
        ))}
        {aside ? <div className="mt-4">{aside}</div> : null}
      </nav>
      <section className="flex min-w-0 flex-col gap-5" data-testid={`setup-step-${step}`}>
        {children}
      </section>
    </div>
  );
}

function Footer({
  onBack,
  onNext,
  next,
  disabled,
}: {
  onBack?: () => void;
  onNext: () => void;
  next?: string;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div className="mt-2 flex items-center gap-2 border-t border-line pt-4">
      {onBack ? (
        <Button variant="ghost" onClick={onBack} data-testid="setup-back">
          {t("wizard.back")}
        </Button>
      ) : null}
      <Button variant="primary" className="ml-auto" onClick={onNext} disabled={disabled} data-testid="setup-next">
        {next ?? t("wizard.next")}
      </Button>
    </div>
  );
}

/** First-run setup (M3.5): welcome and privacy, the machine, local or hosted,
 * models, providers, background downloads and a first image. */
export function SetupWizard() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: advice } = $api.useQuery("get", "/api/setup/recommendations");
  const [step, setStep] = useState<StepId>("welcome");
  const [mode, setMode] = useState<Mode | null>(null);
  const [packs, setPacks] = useState<Set<string> | null>(null);
  const [variants, setVariants] = useState<Record<string, string>>({});
  const [accepted, setAccepted] = useState(false);
  const [applied, setApplied] = useState(false);

  // The recommendation decides the starting mode and packs; the person may change both.
  const chosenMode: Mode = mode ?? advice?.mode ?? "hybrid";
  const chosenPacks =
    packs ?? new Set((advice?.packs ?? []).filter((p) => p.preselected && packReady(p)).map((p) => p.id));
  const selected = chosenMode === "api_first" ? new Set<string>() : chosenPacks;
  const steps = stepsFor(chosenMode, selected.size);

  function go(delta: number) {
    const index = steps.indexOf(step);
    setStep(steps[Math.min(steps.length - 1, Math.max(0, index + delta))] ?? "welcome");
  }

  async function finish(state: "skipped" | "done", to: { to: string; search?: Record<string, string> }) {
    const body = { setup: state };
    queryClient.setQueryData<AppSettings>(SETTINGS_KEY, (old) => (old ? { ...old, ...body } : old));
    await fetchClient.PATCH("/api/settings", { body });
    void navigate(to as never);
  }

  const skip = (
    <Button
      variant="ghost"
      size="sm"
      className="self-start"
      onClick={() => void finish("skipped", { to: "/" })}
      data-testid="setup-skip"
    >
      {t("wizard.skip")}
    </Button>
  );

  return (
    <Shell step={step} steps={steps} aside={step !== "welcome" && step !== "first" ? skip : null}>
      {step === "welcome" ? (
        <>
          <h1 className="font-display text-4xl font-semibold uppercase">{t("wizard.welcome.title")}</h1>
          <p className="max-w-prose text-muted">{t("wizard.welcome.lede")}</p>
          <ul className="flex max-w-prose flex-col gap-2 text-sm">
            {(["local", "keys", "network"] as const).map((key) => (
              <li key={key} className="flex gap-2">
                <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
                {t(`wizard.welcome.${key}`)}
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2">
            {skip}
            <Button variant="primary" className="ml-auto" onClick={() => go(1)} data-testid="setup-start">
              {t("wizard.welcome.start")}
            </Button>
          </div>
        </>
      ) : null}
      {step === "machine" ? <MachineStep onBack={() => go(-1)} onNext={() => go(1)} /> : null}
      {step === "mode" && advice ? (
        <ModeStep advice={advice} mode={chosenMode} onMode={setMode} onBack={() => go(-1)} onNext={() => go(1)} />
      ) : null}
      {step === "models" && advice ? (
        <ModelsStep
          advice={advice}
          packs={chosenPacks}
          onPacks={setPacks}
          variants={variants}
          onVariants={setVariants}
          accepted={accepted}
          onAccepted={setAccepted}
          onBack={() => go(-1)}
          onNext={() => go(1)}
        />
      ) : null}
      {step === "connect" ? (
        <ConnectStep
          advice={advice}
          hostedOnly={chosenMode === "api_first"}
          onBack={() => go(-1)}
          onNext={() => go(1)}
        />
      ) : null}
      {step === "download" ? (
        <DownloadStep
          packs={[...selected]}
          variants={variants}
          accepted={accepted}
          applied={applied}
          onApplied={() => setApplied(true)}
          onBack={() => go(-1)}
          onNext={() => go(1)}
        />
      ) : null}
      {step === "first" ? (
        <FirstImageStep
          onBack={() => go(-1)}
          onOpen={(assetId) => void finish("done", { to: "/image", search: { view: assetId } })}
          onDone={() => void finish("done", { to: "/" })}
        />
      ) : null}
    </Shell>
  );
}

function MachineStep({ onBack, onNext }: { onBack: () => void; onNext: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data: hardware } = $api.useQuery("get", "/api/hardware");
  const { data: preflight } = $api.useQuery("get", "/api/setup/preflight");

  async function setTier(value: string) {
    const body = { hardware_tier: value as AppSettings["hardware_tier"] };
    await fetchClient.PATCH("/api/settings", { body });
    for (const key of [HARDWARE_KEY, RECOMMENDATIONS_KEY, ["get", "/api/setup/preflight"] as const]) {
      void refresh(queryClient, { queryKey: key });
    }
  }

  const profile = hardware?.profile;
  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.machine.title")}</h1>
      {profile ? (
        <div
          className="flex flex-wrap items-center gap-3 rounded-lg border border-line p-3"
          data-testid="setup-machine"
        >
          <Cpu className="size-5 text-tungsten" aria-hidden />
          <span className="font-medium">{profile.gpu ? profile.gpu.name : t("machine.noGpu")}</span>
          {profile.gpu ? <span className="text-sm text-muted">{memoryLabel(profile, t)}</span> : null}
          <span className="rounded-full bg-tungsten-soft px-2.5 py-0.5 font-mono text-xs" data-testid="setup-tier">
            {t(`machine.tiers.${profile.tier}`)}
          </span>
          <select
            className={cn(inputClass, "ml-auto w-auto")}
            value={profile.tier_overridden ? profile.tier : "auto"}
            onChange={(e) => void setTier(e.target.value)}
            aria-label={t("machine.tierLabel")}
          >
            <option value="auto">
              {t("machine.automatic", { tier: t(`machine.tiers.${profile.detected_tier}`) })}
            </option>
            {hardware.tiers.map((tier) => (
              <option key={tier} value={tier}>
                {t(`machine.tiers.${tier}`)}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      <ul className="flex flex-col gap-2" data-testid="setup-checks">
        {(preflight?.checks ?? []).map((check) => (
          <li key={check.id} className="flex items-start gap-2 text-sm" data-status={check.status}>
            {check.status === "pass" ? (
              <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-ok" aria-label={t("wizard.machine.pass")} />
            ) : check.status === "warn" ? (
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-tungsten" aria-label={t("wizard.machine.warn")} />
            ) : (
              <XCircle className="mt-0.5 size-4 shrink-0 text-danger" aria-label={t("wizard.machine.fail")} />
            )}
            <span>
              <span className="font-medium">{check.label}</span> <span className="text-muted">{check.detail}</span>
              {check.fix ? <span className="block text-tungsten">{check.fix}</span> : null}
            </span>
          </li>
        ))}
      </ul>
      <Footer onBack={onBack} onNext={onNext} />
    </>
  );
}

function ModeStep({
  advice,
  mode,
  onMode,
  onBack,
  onNext,
}: {
  advice: Recommendation;
  mode: Mode;
  onMode: (mode: Mode) => void;
  onBack: () => void;
  onNext: () => void;
}) {
  const { t } = useTranslation();
  const options: { id: Mode; icon: ReactNode }[] = [
    { id: "local", icon: <Cpu className="size-5 text-tungsten" aria-hidden /> },
    { id: "hybrid", icon: <Layers className="size-5 text-tungsten" aria-hidden /> },
    { id: "api_first", icon: <Cloud className="size-5 text-daylight" aria-hidden /> },
  ];
  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.mode.title")}</h1>
      <div role="radiogroup" aria-label={t("wizard.mode.title")} className="grid gap-3 md:grid-cols-3">
        {options.map((option) => (
          <button
            key={option.id}
            type="button"
            role="radio"
            aria-checked={mode === option.id}
            onClick={() => onMode(option.id)}
            className={cn(
              "flex flex-col gap-2 rounded-lg border p-4 text-left",
              mode === option.id ? "border-tungsten bg-tungsten-soft/40" : "border-line hover:bg-raised",
            )}
            data-testid={`setup-mode-${option.id}`}
          >
            <span className="flex items-center gap-2 font-medium">
              {option.icon}
              {t(`wizard.mode.${option.id}`)}
            </span>
            <span className="text-sm text-muted">{t(`wizard.mode.${option.id}Help`)}</span>
            {advice.mode === option.id ? (
              <span className="w-fit rounded-full bg-ok/15 px-2 py-px font-mono text-[11px] text-ok">
                {t("wizard.mode.recommended")}
              </span>
            ) : null}
          </button>
        ))}
      </div>
      <p className="text-sm text-muted">{t(`setup.modes.${advice.mode}`)}</p>
      <Footer onBack={onBack} onNext={onNext} />
    </>
  );
}

/** The chosen variant's verified-on badge and time estimate (M3.7). */
function VariantFacts({ model, chosen }: { model: Schemas["ModelChoice"]; chosen: string | undefined }) {
  const variant = model.variants.find((v) => v.variant_id === (chosen ?? model.variant.variant_id)) ?? model.variant;
  return (
    <span className="flex items-center gap-2" data-testid={`setup-variant-facts-${model.model_id}`}>
      <VerifiedBadge verified={variant.verified_on} />
      <TimeChip estimate={variant.estimate} />
    </span>
  );
}

function ModelsStep({
  advice,
  packs,
  onPacks,
  variants,
  onVariants,
  accepted,
  onAccepted,
  onBack,
  onNext,
}: {
  advice: Recommendation;
  packs: Set<string>;
  onPacks: (packs: Set<string>) => void;
  variants: Record<string, string>;
  onVariants: (variants: Record<string, string>) => void;
  accepted: boolean;
  onAccepted: (accepted: boolean) => void;
  onBack: () => void;
  onNext: () => void;
}) {
  const { t } = useTranslation();
  const { data: engines = [] } = $api.useQuery("get", "/api/engines");
  const chosen = advice.packs.filter((p) => packs.has(p.id));
  const models = chosen.flatMap((p) => p.models);
  const chosenVariant = (m: PackChoice["models"][number]) =>
    m.variants.find((v) => v.variant_id === (variants[m.model_id] ?? m.variant.variant_id)) ?? m.variant;
  const bytesOf = (m: PackChoice["models"][number]) => chosenVariant(m).bytes;
  // The engines the chosen variants run on here (M3.8), the ones still to install.
  const needed = new Set<string>(models.map((m) => chosenVariant(m).fit.engine ?? "comfyui"));
  const engineBytes = engines
    .filter((e) => needed.has(e.id) && e.status === "missing")
    .reduce((sum, e) => sum + (e.install_bytes ?? 0), 0);
  const total = models.reduce((sum, m) => sum + bytesOf(m), 0) + engineBytes;
  const licenses = [...new Set(models.filter((m) => m.license.accept).map((m) => m.license.name))];

  function toggle(id: string, on: boolean) {
    const next = new Set(packs);
    if (on) next.add(id);
    else next.delete(id);
    onPacks(next);
  }

  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.models.title")}</h1>
      <p className="text-sm text-muted">{t("wizard.models.lede")}</p>
      <ul className="flex flex-col gap-3">
        {advice.packs.map((pack) => {
          const ready = packReady(pack);
          return (
            <li
              key={pack.id}
              className={cn(
                "flex flex-col gap-2 rounded-lg border p-3",
                packs.has(pack.id) ? "border-ink" : "border-line",
              )}
              data-testid={`setup-pack-${pack.id}`}
            >
              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  className="size-4 accent-[var(--tungsten)]"
                  checked={packs.has(pack.id) && ready}
                  disabled={!ready}
                  onChange={(e) => toggle(pack.id, e.target.checked)}
                  data-testid="setup-pack-check"
                />
                <span className="font-medium">{pack.name}</span>
                <FitBadge rating={pack.rating} />
                <span className="ml-auto font-mono text-xs text-muted">
                  {ready ? gigabytes(pack.bytes) : t("wizard.models.later")}
                </span>
              </label>
              <p className="text-sm text-muted">{pack.description}</p>
              {ready && packs.has(pack.id)
                ? pack.models.map((m) => (
                    <div key={m.model_id} className="flex flex-wrap items-center gap-2 pl-7 text-sm">
                      <span>{m.name}</span>
                      <select
                        className={cn(inputClass, "h-7 w-auto py-0 text-xs")}
                        value={variants[m.model_id] ?? m.variant.variant_id}
                        onChange={(e) => onVariants({ ...variants, [m.model_id]: e.target.value })}
                        aria-label={t("wizard.models.variant", { name: m.name })}
                        data-testid={`setup-variant-${m.model_id}`}
                      >
                        {m.variants.map((v) => (
                          <option key={v.variant_id} value={v.variant_id}>
                            {[
                              v.label,
                              gigabytes(v.bytes),
                              t(`setup.ratings.${v.fit.rating}`),
                              v.estimate ? durationText(t, v.estimate.seconds) : null,
                              v.verified_on.some((seen) => seen.here) ? t("wizard.models.verified") : null,
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </option>
                        ))}
                      </select>
                      <VariantFacts model={m} chosen={variants[m.model_id]} />
                      {m.license.accept ? <span className="text-xs text-tungsten">{m.license.name}</span> : null}
                    </div>
                  ))
                : null}
            </li>
          );
        })}
      </ul>
      {licenses.length ? (
        <label className="flex items-start gap-2 text-sm" data-testid="setup-licenses">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-[var(--tungsten)]"
            checked={accepted}
            onChange={(e) => onAccepted(e.target.checked)}
            data-testid="setup-accept-licenses"
          />
          {t("wizard.models.accept", { names: licenses.join(", ") })}
        </label>
      ) : null}
      <p className="text-sm" data-testid="setup-download-total">
        {models.length
          ? t("wizard.models.total", { size: gigabytes(total), free: advice.disk_free_gb })
          : t("wizard.models.none")}
      </p>
      <Footer onBack={onBack} onNext={onNext} disabled={licenses.length > 0 && !accepted} />
    </>
  );
}

function ConnectStep({
  advice,
  hostedOnly,
  onBack,
  onNext,
}: {
  advice?: Recommendation;
  hostedOnly: boolean;
  onBack: () => void;
  onNext: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data: connections = [] } = $api.useQuery("get", "/api/connections");
  const recommended = new Set(
    (advice?.providers ?? [])
      .filter((p) => p.recommended)
      .flatMap((p) => (p.id === "llm" ? ["openai", "anthropic", "google"] : [p.id])),
  );
  const shown = connections
    .filter((c) => !c.test && PROVIDER_ORDER.includes(c.provider))
    .sort((a, b) => PROVIDER_ORDER.indexOf(a.provider) - PROVIDER_ORDER.indexOf(b.provider));
  const changed = () => {
    void refresh(queryClient, { queryKey: CONNECTIONS_KEY });
    void refresh(queryClient, { queryKey: ["get", "/api/models"] });
  };
  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.connect.title")}</h1>
      <p className="text-sm text-muted">{t(hostedOnly ? "wizard.connect.hostedOnly" : "wizard.connect.lede")}</p>
      <div className="flex flex-col gap-3">
        {shown.map((connection) => (
          <div key={connection.provider} className="flex flex-col gap-1">
            {recommended.has(connection.provider) ? (
              <span className="font-mono text-[11px] uppercase tracking-wider text-ok">
                {t("wizard.connect.recommended")}
              </span>
            ) : null}
            <ConnectionCard connection={connection} onChanged={changed} />
          </div>
        ))}
      </div>
      <Footer onBack={onBack} onNext={onNext} next={t("wizard.connect.next")} />
    </>
  );
}

function DownloadStep({
  packs,
  variants,
  accepted,
  applied,
  onApplied,
  onBack,
  onNext,
}: {
  packs: string[];
  variants: Record<string, string>;
  accepted: boolean;
  applied: boolean;
  onApplied: () => void;
  onBack: () => void;
  onNext: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data: models = [] } = $api.useQuery("get", "/api/local-models");
  const { data: engines = [] } = $api.useQuery("get", "/api/engines");
  const { data: jobs = [] } = useJobs();
  const [problem, setProblem] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (applied || started.current) return;
    started.current = true;
    void (async () => {
      const { error } = await fetchClient.POST("/api/setup/apply", {
        body: { packs, variants, accept_licenses: accepted },
      });
      if (error) {
        setProblem(errorMessage(error));
        started.current = false;
        return;
      }
      onApplied();
      void refresh(queryClient, { queryKey: ["get", "/api/local-models"] });
      void refresh(queryClient, { queryKey: ["get", "/api/engines"] });
    })();
  }, [applied, packs, variants, accepted, onApplied, queryClient]);

  const rows = models.flatMap((m) =>
    Object.values(m.installs).map((install) => ({ name: m.name, install, label: install.variant_id })),
  );
  // The engines the downloads run on here (M3.8).
  const needed = new Set<string>(
    rows.map(
      ({ install }) =>
        models.find((m) => m.model_id === install.model_id)?.variants.find((v) => v.variant_id === install.variant_id)
          ?.fit.engine ?? "comfyui",
    ),
  );
  const shown = engines.filter((e) => needed.has(e.id) && (e.install_job_id || e.status !== "missing"));
  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.download.title")}</h1>
      <p className="text-sm text-muted">{t("wizard.download.lede")}</p>
      {problem ? (
        <p className="text-sm text-danger" data-testid="setup-download-problem">
          {problem}
        </p>
      ) : null}
      <ul className="flex flex-col gap-3" data-testid="setup-downloads">
        {shown.map((engine) => {
          const engineJob = jobs.find((j) => j.id === engine.install_job_id);
          return (
            <li
              key={engine.id}
              className="flex flex-col gap-1"
              data-testid="setup-download-engine"
              data-engine={engine.id}
              data-status={engine.status}
            >
              <span className="flex items-center gap-2 text-sm">
                <Download className="size-4 text-muted" aria-hidden />
                {t("wizard.download.engine", { name: engine.name })}
                <span className="ml-auto font-mono text-xs text-muted">{t(`engine.status.${engine.status}`)}</span>
              </span>
              <Progress
                value={engine.status === "missing" || engine.status === "installing" ? (engineJob?.progress ?? 0) : 1}
                label={engine.name}
              />
            </li>
          );
        })}
        {rows.map(({ name, install }) => (
          <li
            key={install.id}
            className="flex flex-col gap-1"
            data-testid="setup-download-model"
            data-model={`${install.model_id}/${install.variant_id}`}
            data-status={install.status}
          >
            <span className="flex items-center gap-2 text-sm">
              <Download className="size-4 text-muted" aria-hidden />
              {name}
              <span className="ml-auto font-mono text-xs text-muted">
                {gigabytes(install.bytes_done)} / {gigabytes(install.bytes_total)}
              </span>
            </span>
            <Progress value={install.bytes_total ? install.bytes_done / install.bytes_total : 0} label={name} />
            {install.error_message ? <span className="text-xs text-danger">{install.error_message}</span> : null}
          </li>
        ))}
      </ul>
      <Footer onBack={onBack} onNext={onNext} next={t("wizard.download.next")} />
    </>
  );
}

function FirstImageStep({
  onBack,
  onOpen,
  onDone,
}: {
  onBack: () => void;
  onOpen: (assetId: string) => void;
  onDone: () => void;
}) {
  const { t } = useTranslation();
  const [prompt, setPrompt] = useState(() => t("wizard.first.prompt"));
  const [generationId, setGenerationId] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // Auto's choice among real models (not the mock engine), checked again
  // while downloads finish or a provider is connected.
  const { data: route } = $api.useQuery(
    "get",
    "/api/route",
    { params: { query: { mode: "image" } } },
    { refetchInterval: generationId === null ? 3000 : false },
  );
  const { data: generation } = $api.useQuery(
    "get",
    "/api/generations/{generation_id}",
    { params: { path: { generation_id: generationId ?? "" } } },
    {
      enabled: generationId !== null,
      refetchInterval: (query) =>
        ["succeeded", "failed", "cancelled"].includes(query.state.data?.status ?? "") ? false : 1000,
    },
  );
  const routed = firstImageModel(route?.options ?? []);
  const running = generationId !== null && !["succeeded", "failed", "cancelled"].includes(generation?.status ?? "");

  async function generate() {
    setProblem(null);
    const { data, error } = await fetchClient.POST("/api/generations", {
      body: { mode: "image", model: routed?.id ?? "auto", prompt, params: {} },
    });
    if (error || !data?.[0]) {
      setProblem(errorMessage(error));
      return;
    }
    setGenerationId(data[0].id);
  }

  const asset = generation?.status === "succeeded" ? generation.asset : null;
  return (
    <>
      <h1 className="font-display text-3xl font-semibold">{t("wizard.first.title")}</h1>
      <p className="text-sm text-muted" data-testid="setup-first-route">
        {routed ? t("wizard.first.with", { name: routed.name }) : t("wizard.first.waiting")}
      </p>
      <textarea
        className={cn(inputClass, "min-h-20")}
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        aria-label={t("wizard.first.promptLabel")}
        data-testid="setup-first-prompt"
      />
      <div className="flex items-center gap-2">
        <Button
          variant="primary"
          onClick={() => void generate()}
          disabled={!routed || running || !prompt.trim()}
          data-testid="setup-first-generate"
        >
          <Sparkles />
          {t("wizard.first.generate")}
        </Button>
        {running ? <span className="text-sm text-muted">{t("wizard.first.running")}</span> : null}
      </div>
      {problem || generation?.status === "failed" ? (
        <p className="text-sm text-danger" data-testid="setup-first-problem">
          {problem ?? generation?.error_message}
        </p>
      ) : null}
      {asset ? (
        <figure className="flex flex-col gap-3" data-testid="setup-first-result">
          <img src={asset.url} alt={prompt} className="max-h-[50vh] w-fit rounded-lg border border-line" />
          <figcaption className="text-sm text-muted">
            {t("wizard.first.made", {
              name: route?.options.find((o) => o.id === generation?.model_id)?.name ?? generation?.model_id,
            })}
          </figcaption>
          <Button variant="primary" className="w-fit" onClick={() => onOpen(asset.id)} data-testid="setup-open">
            {t("wizard.first.open")}
          </Button>
        </figure>
      ) : null}
      <div className="mt-2 flex items-center gap-2 border-t border-line pt-4">
        <Button variant="ghost" onClick={onBack} data-testid="setup-back">
          {t("wizard.back")}
        </Button>
        <Button variant="ghost" className="ml-auto" onClick={onDone} data-testid="setup-finish">
          {t("wizard.first.finish")}
        </Button>
      </div>
    </>
  );
}
