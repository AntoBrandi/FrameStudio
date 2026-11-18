import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Cpu, Download, LoaderCircle, MonitorCheck } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { $api, errorMessage, fetchClient, type Schemas } from "@/api/client";
import { refresh } from "@/api/events";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/misc";
import { useJobs } from "@/features/jobs/JobTray";
import { cn } from "@/lib/utils";

type LocalModel = Schemas["LocalModelOut"];
type LocalModels = Schemas["LocalModels"];
type Where = LocalModels["choice"];

const FIT_STYLE: Record<NonNullable<LocalModel["gpu_fit"]>["rating"], string> = {
  fits: "text-muted",
  offload: "text-tungsten",
  experimental: "text-tungsten",
  wont_fit: "text-danger",
};

export const LOCAL_LLM_KEY = ["get", "/api/llm/local"] as const;

function CheckResult({ model, passMark }: { model: LocalModel; passMark: number }) {
  const { t } = useTranslation();
  const check = model.check;
  if (!check) return <span className="text-xs text-muted">{t("localLlm.notChecked")}</span>;
  const valid = Math.round(check.valid * 50);
  return (
    <span className={check.passed ? "text-xs text-ok" : "text-xs text-danger"} data-testid="local-check">
      {t(check.passed ? "localLlm.passed" : "localLlm.failed", {
        valid,
        total: 50,
        need: Math.ceil(passMark * 50),
      })}
      {check.source === "bundled" ? ` · ${t("localLlm.bundled")}` : ""}
    </span>
  );
}

/** Where the language model runs (setting ``llm_placement``): Automatic
 * (the CPU on small GPUs, so pictures keep the GPU), the CPU or the GPU. */
function WhereChoice({ data }: { data: LocalModels }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Where | null>(null);
  const [reinstalling, setReinstalling] = useState(false);
  const value = draft ?? data.choice;

  async function choose(next: Where) {
    setDraft(next); // show it at once; the settings event confirms it
    const { error } = await fetchClient.PATCH("/api/settings", { body: { llm_placement: next } });
    if (error) {
      setDraft(null);
      toast.error(errorMessage(error));
    }
    void refresh(queryClient, { queryKey: LOCAL_LLM_KEY });
  }

  async function installGpuBuild() {
    setReinstalling(true);
    const { error } = await fetchClient.POST("/api/engines/{engine_id}/install", {
      params: { path: { engine_id: "llamacpp" } },
    });
    if (error) {
      setReinstalling(false);
      toast.error(errorMessage(error));
      return;
    }
    void refresh(queryClient, { queryKey: ["get", "/api/engines"] });
    void refresh(queryClient, { queryKey: ["get", "/api/jobs"] });
  }

  const hint = value === "auto" ? data.automatic : value;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium" id="local-llm-where">
          {t("localLlm.runsOn")}
        </span>
        <div
          role="radiogroup"
          aria-labelledby="local-llm-where"
          className="inline-flex rounded-lg border border-line p-0.5"
          data-testid="local-llm-placement"
        >
          {(["auto", "cpu", "gpu"] as const).map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={value === option}
              onClick={() => void choose(option)}
              className={cn(
                "rounded-md px-3 py-1 text-xs",
                value === option ? "bg-tungsten/15 font-medium text-ink" : "text-muted hover:text-ink",
              )}
              data-testid={`local-llm-where-${option}`}
            >
              {option === "auto"
                ? t("localLlm.where.auto", { where: t(`localLlm.where.${data.automatic}`) })
                : t(`localLlm.where.${option}`)}
            </button>
          ))}
        </div>
      </div>
      <p className="text-xs text-muted" data-testid="local-llm-note">
        {data.note ?? t(`localLlm.whereHint.${hint}`)}
        {draft !== null && data.engine_installed ? ` ${t("localLlm.takesEffect")}` : ""}
      </p>
      {data.outdated ? (
        <div
          className="flex flex-wrap items-center gap-3 rounded-lg border border-tungsten/50 bg-tungsten-soft/40 p-3"
          data-testid="local-llm-outdated"
        >
          <p className="flex min-w-0 flex-1 items-start gap-2 text-sm">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-tungsten" aria-hidden />
            {t("localLlm.outdated")}
          </p>
          <Button
            size="sm"
            variant="primary"
            disabled={reinstalling}
            onClick={() => void installGpuBuild()}
            data-testid="local-llm-install-gpu"
          >
            {reinstalling ? <LoaderCircle className="animate-spin" /> : <Download />}
            {t("localLlm.installGpuBuild")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

/** Language models on this computer (plan step M6.7): llama.cpp's installed
 * models, the tool-call check that decides which ones the Director may use,
 * and where they run. */
export function LocalModelsSection() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data } = $api.useQuery("get", "/api/llm/local");
  const { data: jobs = [] } = useJobs();
  const [started, setStarted] = useState<Record<string, string>>({});

  async function check(model: LocalModel) {
    const { data: job, error } = await fetchClient.POST("/api/llm/local/{model_id}/check", {
      params: { path: { model_id: model.model_id } },
    });
    if (error || !job) {
      toast.error(errorMessage(error));
      return;
    }
    setStarted((s) => ({ ...s, [model.model_id]: job.job_id }));
    void refresh(queryClient, { queryKey: ["get", "/api/jobs"] });
  }

  if (!data) return null;
  return (
    <section className="flex flex-col gap-3" aria-labelledby="local-llm-title" data-testid="local-llm">
      <div className="flex items-center gap-2">
        <MonitorCheck className="size-4 text-tungsten" aria-hidden />
        <h3 id="local-llm-title" className="text-sm font-semibold">
          {t("localLlm.title")}
        </h3>
      </div>
      {data.has_gpu ? <WhereChoice data={data} /> : null}
      {!data.engine_installed || data.models.length === 0 ? (
        <p className="text-sm text-muted" data-testid="local-llm-empty">
          {t(data.engine_installed ? "localLlm.noModel" : "localLlm.noEngine")}
        </p>
      ) : (
        <>
          {data.has_gpu ? null : (
            <p className="flex items-center gap-1.5 text-xs text-muted">
              <Cpu className="size-3.5" aria-hidden />
              {t("localLlm.onCpu")}
            </p>
          )}
          <ul className="flex flex-col gap-2">
            {data.models.map((model) => {
              const job = jobs.find((j) => j.id === started[model.model_id]);
              const running = job && (job.state === "queued" || job.state === "running");
              return (
                <li
                  key={model.model_id}
                  className="flex flex-wrap items-center gap-3 rounded-lg border border-line p-3"
                  data-testid="local-llm-model"
                  data-offered={model.offered}
                >
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className="text-sm font-medium">
                      {model.name}
                      {model.offered ? (
                        <span className="ml-2 rounded-full bg-ok/15 px-2 text-[10px] text-ok">
                          {t("localLlm.offered")}
                        </span>
                      ) : null}
                    </span>
                    {running ? (
                      <div className="flex items-center gap-2">
                        <Progress value={job.progress} label={t("localLlm.checking")} className="w-40" />
                        <span className="text-xs text-muted">{job.message ?? t("localLlm.checking")}</span>
                      </div>
                    ) : (
                      <CheckResult model={model} passMark={data.pass_mark} />
                    )}
                    {model.gpu_fit ? (
                      <span className={cn("text-xs", FIT_STYLE[model.gpu_fit.rating])} data-testid="local-gpu-fit">
                        {model.gpu_fit.reason}
                      </span>
                    ) : null}
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={Boolean(running)}
                    onClick={() => void check(model)}
                    data-testid="local-llm-check"
                  >
                    {running ? <LoaderCircle className="animate-spin" /> : null}
                    {t(model.check ? "localLlm.checkAgain" : "localLlm.check")}
                  </Button>
                </li>
              );
            })}
          </ul>
          <p className="text-xs text-muted">{t("localLlm.hint", { percent: Math.round(data.pass_mark * 100) })}</p>
        </>
      )}
    </section>
  );
}
