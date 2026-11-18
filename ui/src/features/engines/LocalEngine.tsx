import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Download, Gauge, Play, Square, Trash2, Zap } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { $api, errorMessage, type Schemas } from "@/api/client";
import { isActive, refresh } from "@/api/events";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/misc";
import { gigabytes } from "@/features/hardware/Recommendations";
import { useJobs } from "@/features/jobs/JobTray";
import { cn } from "@/lib/utils";

export type EngineOut = Schemas["EngineOut"];
/** What the event stream sends: the engine without its install plan. */
export type EngineState = Omit<EngineOut, "plan" | "plan_note" | "installable">;
export const ENGINES_KEY = ["get", "/api/engines"] as const;

/** An engine update from the event stream (EngineState, without the install
 * plan), merged into the cached list. */
export function applyEngine(list: EngineOut[] | undefined, state: EngineState): EngineOut[] | undefined {
  return list?.map((e) => (e.id === state.id ? { ...e, ...state } : e));
}

const STATUS_STYLE: Record<EngineOut["status"], string> = {
  missing: "border-line text-muted",
  installing: "border-tungsten/60 text-tungsten",
  installed: "border-line text-ink",
  starting: "border-tungsten/60 text-tungsten",
  running: "border-ok/60 text-ok",
  failed: "border-danger/60 text-danger",
};

function DynamicVram({ engine }: { engine: EngineOut }) {
  const { t } = useTranslation();
  if (engine.dynamic_vram === null) return null;
  return engine.dynamic_vram ? (
    <span className="inline-flex items-center gap-1 text-xs text-ok" data-testid="engine-dynamic-vram">
      <Zap className="size-3.5" aria-hidden />
      {t("engine.dynamicOn")}
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-xs text-tungsten" data-testid="engine-dynamic-vram">
      <AlertTriangle className="size-3.5" aria-hidden />
      {t("engine.dynamicOff")}
    </span>
  );
}

/** One local engine (M3.3): what an install brings and weighs, its progress,
 * start and stop, freeing GPU memory, and whether Dynamic VRAM came up. */
function EngineCard({ engine }: { engine: EngineOut }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data: jobs = [] } = useJobs();
  const [confirm, setConfirm] = useState<"install" | "uninstall" | null>(null);
  const [busy, setBusy] = useState(false);
  const path = { params: { path: { engine_id: engine.id } } };
  const install = $api.useMutation("post", "/api/engines/{engine_id}/install");
  const start = $api.useMutation("post", "/api/engines/{engine_id}/start");
  const stop = $api.useMutation("post", "/api/engines/{engine_id}/stop");
  const release = $api.useMutation("post", "/api/engines/{engine_id}/release");
  const uninstall = $api.useMutation("delete", "/api/engines/{engine_id}");
  const job = jobs.find((j) => j.id === engine.install_job_id);
  const installing = engine.status === "installing" || (job !== undefined && isActive(job.state));
  const installed = ["installed", "starting", "running"].includes(engine.status) && !installing;
  const failedJob = job && job.state === "failed" && !installed ? job : undefined;

  function settle(next?: EngineOut) {
    if (next) queryClient.setQueryData<EngineOut[]>(ENGINES_KEY, (list) => applyEngine(list, next));
    else void refresh(queryClient, { queryKey: ENGINES_KEY });
  }

  async function act(run: () => Promise<EngineOut | undefined | void>) {
    setBusy(true);
    try {
      settle((await run()) ?? undefined);
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  }

  const size = engine.install_bytes ? gigabytes(engine.install_bytes) : null;

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-line p-3" data-testid={`engine-${engine.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Gauge className="size-4 text-tungsten" aria-hidden />
        <span className="font-medium">{engine.name}</span>
        <span
          className={cn("rounded-full border px-2 py-px font-mono text-[11px]", STATUS_STYLE[engine.status])}
          data-testid="engine-status"
          data-status={installing ? "installing" : engine.status}
        >
          {t(`engine.status.${installing ? "installing" : engine.status}`)}
        </span>
        {engine.version ? <span className="text-xs text-muted">{engine.version}</span> : null}
        <DynamicVram engine={engine} />
      </div>

      {engine.status === "missing" && !installing ? (
        <p className="text-sm text-muted">
          {t("engine.plan", { plan: engine.plan })}
          {size ? ` · ${t("engine.about", { size })}` : ""}
        </p>
      ) : null}
      {engine.plan_note && !installed ? <p className="text-xs text-tungsten">{engine.plan_note}</p> : null}
      {engine.flags.length ? (
        <p className="text-xs text-muted">
          {t("engine.flags")} <code className="font-mono text-[11px] text-ink">{engine.flags.join(" ")}</code>
        </p>
      ) : null}
      {engine.loaded ? (
        <p className="text-xs text-muted" data-testid="engine-loaded">
          {t("engine.loaded", { model: engine.loaded })}
        </p>
      ) : null}
      {engine.status === "running" && engine.runs ? (
        <p className="text-xs text-muted" data-testid="engine-runs">
          {t("engine.runs", { count: engine.runs, loads: engine.loads })}
        </p>
      ) : null}
      {engine.message ? (
        <p className="flex items-start gap-2 text-sm text-tungsten" data-testid="engine-message">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          {engine.message}
        </p>
      ) : null}

      {installing ? (
        <div className="flex flex-col gap-1" data-testid="engine-progress">
          <Progress value={job?.progress ?? 0} label={t("engine.installing")} />
          <span className="text-xs text-muted">{job?.message ?? t("engine.queued")}</span>
        </div>
      ) : null}
      {failedJob ? (
        <p className="text-sm text-danger" data-testid="engine-failed">
          {failedJob.error_message ?? t("engine.failed")}
        </p>
      ) : null}

      {confirm === "install" ? (
        <div
          role="alertdialog"
          aria-label={t("engine.confirmTitle")}
          className="flex flex-col gap-2 rounded-lg border border-tungsten/50 bg-tungsten-soft/40 p-3 text-sm"
          data-testid="engine-confirm"
        >
          <p className="font-medium">{t("engine.confirmTitle")}</p>
          <p className="text-muted">
            {t(engine.id === "comfyui" ? "engine.confirmBody" : "engine.confirmBodySdcpp", {
              size: size ?? "?",
              plan: engine.plan,
            })}
          </p>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="primary"
              disabled={busy}
              data-testid="engine-install-confirm"
              onClick={() => void act(async () => (await install.mutateAsync(path)) as EngineOut)}
            >
              <CheckCircle2 />
              {t("engine.confirmInstall")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setConfirm(null)}>
              {t("engine.cancel")}
            </Button>
          </div>
        </div>
      ) : null}
      {confirm === "uninstall" ? (
        <div
          role="alertdialog"
          aria-label={t("engine.uninstallTitle")}
          className="flex flex-col gap-2 rounded-lg border border-danger/50 p-3 text-sm"
          data-testid="engine-uninstall-confirm"
        >
          <p>
            {t(engine.id === "comfyui" ? "engine.uninstallBody" : "engine.uninstallBodyOther", { name: engine.name })}
          </p>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="danger"
              disabled={busy}
              data-testid="engine-uninstall-yes"
              onClick={() => void act(async () => void (await uninstall.mutateAsync(path)))}
            >
              <Trash2 />
              {t("engine.uninstall")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setConfirm(null)}>
              {t("engine.cancel")}
            </Button>
          </div>
        </div>
      ) : null}

      {confirm === null ? (
        <div className="flex flex-wrap gap-2">
          {!installed && !installing && engine.installable ? (
            <Button size="sm" variant="primary" onClick={() => setConfirm("install")} data-testid="engine-install">
              <Download />
              {size ? t("engine.installSize", { size }) : t("engine.install")}
            </Button>
          ) : null}
          {installed && engine.outdated ? (
            <Button size="sm" variant="primary" onClick={() => setConfirm("install")} data-testid="engine-reinstall">
              <Download />
              {t("engine.reinstall")}
            </Button>
          ) : null}
          {installed && engine.status !== "running" ? (
            <Button
              size="sm"
              disabled={busy || engine.status === "starting"}
              onClick={() => void act(async () => (await start.mutateAsync(path)) as EngineOut)}
              data-testid="engine-start"
            >
              <Play />
              {t("engine.start")}
            </Button>
          ) : null}
          {engine.status === "running" ? (
            <>
              <Button
                size="sm"
                disabled={busy}
                onClick={() => void act(async () => (await stop.mutateAsync(path)) as EngineOut)}
                data-testid="engine-stop"
              >
                <Square />
                {t("engine.stop")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy || !engine.loaded}
                onClick={() => void act(async () => (await release.mutateAsync(path)) as EngineOut)}
                data-testid="engine-release"
                title={t("engine.releaseHint")}
              >
                {t("engine.release")}
              </Button>
            </>
          ) : null}
          {installed ? (
            <Button
              size="sm"
              variant="ghost"
              className="ml-auto"
              disabled={busy}
              onClick={() => setConfirm("uninstall")}
              data-testid="engine-uninstall"
            >
              <Trash2 />
              {t("engine.uninstall")}
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** Settings › Machine › Local engine. */
export function LocalEngines() {
  const { t } = useTranslation();
  const { data: engines = [] } = $api.useQuery("get", "/api/engines");
  if (!engines.length) return null;
  return (
    <div className="flex flex-col gap-2" data-testid="local-engines">
      <h3 className="font-mono text-[11px] uppercase tracking-wider text-muted">{t("engine.title")}</h3>
      <p className="text-xs text-muted">{t("engine.help")}</p>
      {engines.map((engine) => (
        <EngineCard key={engine.id} engine={engine} />
      ))}
    </div>
  );
}
