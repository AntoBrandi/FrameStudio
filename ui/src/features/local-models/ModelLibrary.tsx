import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Download, ExternalLink, Pause, Play, ShieldCheck, Star, Trash2, X } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { $api, errorMessage, fetchClient, type Schemas } from "@/api/client";
import { refresh } from "@/api/events";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/misc";
import { FitBadge, gigabytes } from "@/features/hardware/Recommendations";
import { cn } from "@/lib/utils";
import { TimeChip, VerifiedBadge } from "./VariantFacts";

export type LibraryModel = Schemas["LibraryModel"];
type InstallOut = Schemas["InstallOut"];
type VariantFit = Schemas["VariantFit"];

export const LOCAL_MODELS_KEY = ["get", "/api/local-models"] as const;
const KINDS = ["image", "video", "tool", "llm", "test"] as const;

/** An install update from the event stream, applied to the cached list. */
export function applyInstall(models: LibraryModel[] | undefined, install: InstallOut): LibraryModel[] | undefined {
  return models?.map((m) =>
    m.model_id === install.model_id ? { ...m, installs: { ...m.installs, [install.variant_id]: install } } : m,
  );
}

function LicenseDialog({
  model,
  onAccept,
  onCancel,
}: {
  model: LibraryModel;
  onAccept: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const license = model.license;
  return (
    <div
      role="alertdialog"
      aria-label={t("models.licenseTitle", { name: license.name })}
      className="flex flex-col gap-2 rounded-lg border border-tungsten/50 bg-tungsten-soft/40 p-3 text-sm"
      data-testid="license-dialog"
    >
      <p className="font-medium">{t("models.licenseTitle", { name: license.name })}</p>
      {license.notes ? <p className="text-muted">{license.notes}</p> : null}
      {license.url ? (
        <a
          href={license.url}
          target="_blank"
          rel="noreferrer noopener"
          className="inline-flex w-fit items-center gap-1 text-daylight hover:underline"
        >
          {t("models.readLicense")}
          <ExternalLink className="size-3.5" aria-hidden />
        </a>
      ) : null}
      <div className="flex gap-2">
        <Button size="sm" variant="primary" onClick={onAccept} data-testid="accept-license">
          <CheckCircle2 />
          {t("models.acceptAndDownload")}
        </Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          {t("models.cancel")}
        </Button>
      </div>
    </div>
  );
}

function InstallState({ install }: { install: InstallOut }) {
  const { t, i18n } = useTranslation();
  const fraction = install.bytes_total ? install.bytes_done / install.bytes_total : 0;
  if (install.status === "installed") {
    const when = install.verified_at
      ? new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(
          new Date(install.verified_at),
        )
      : "";
    return (
      <span className="inline-flex items-center gap-1 text-xs text-ok">
        <ShieldCheck className="size-3.5" aria-hidden />
        {t("models.installed", { when })}
      </span>
    );
  }
  if (install.status === "verifying") return <span className="text-xs text-muted">{t("models.verifying")}</span>;
  if (install.status === "failed") {
    return (
      <span className="text-xs text-danger" role="status">
        {install.error_message}
      </span>
    );
  }
  return (
    <div className="flex min-w-48 flex-1 flex-col gap-1">
      <Progress value={fraction} label={t(`models.statuses.${install.status}`)} />
      <span className="font-mono text-[11px] text-muted">
        {t(`models.statuses.${install.status}`)} · {gigabytes(install.bytes_done)} / {gigabytes(install.bytes_total)}
      </span>
    </div>
  );
}

function VariantRow({ model, variant }: { model: LibraryModel; variant: VariantFit }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const install = model.installs[variant.variant_id];
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);

  async function act(action: () => Promise<{ error?: unknown; data?: unknown }>) {
    setBusy(true);
    const { error } = await action();
    setBusy(false);
    if (error) toast.error(errorMessage(error));
    void refresh(queryClient, { queryKey: LOCAL_MODELS_KEY });
  }

  function start(accept: boolean) {
    setAsking(false);
    void act(() =>
      fetchClient.POST("/api/local-models/{model_id}/variants/{variant_id}/install", {
        params: { path: { model_id: model.model_id, variant_id: variant.variant_id } },
        body: { accept_license: accept },
      }),
    );
  }
  const path = install ? { params: { path: { install_id: install.id } } } : null;

  return (
    <li
      className="flex flex-col gap-2 border-t border-line py-2 first:border-t-0"
      data-testid="model-variant"
      data-variant={`${model.model_id}/${variant.variant_id}`}
      data-status={install?.status ?? "none"}
    >
      <div className="flex items-start gap-2">
        <div className="flex min-h-8 min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-mono text-xs">{variant.label}</span>
          <span className="font-mono text-[11px] text-muted">{gigabytes(variant.bytes)}</span>
          <FitBadge rating={variant.fit.rating} reason={variant.fit.reason} />
          {variant.curated ? (
            <span
              className="inline-flex items-center gap-0.5 text-[11px] text-tungsten"
              title={t("models.curatedHint")}
            >
              <Star className="size-3" aria-hidden />
              {t("models.curated")}
            </span>
          ) : null}
          <VerifiedBadge verified={variant.verified_on} />
          <TimeChip estimate={variant.estimate} />
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">
          {!install ? (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => (model.license_accepted ? start(false) : setAsking(true))}
              data-testid="model-download"
            >
              <Download />
              {t("models.download")}
            </Button>
          ) : null}
          {install && (install.status === "queued" || install.status === "downloading") && path ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => void act(() => fetchClient.POST("/api/local-models/installs/{install_id}/pause", path))}
              data-testid="model-pause"
            >
              <Pause />
              {t("models.pause")}
            </Button>
          ) : null}
          {install && (install.status === "paused" || install.status === "failed") && path ? (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void act(() => fetchClient.POST("/api/local-models/installs/{install_id}/resume", path))}
              data-testid="model-resume"
            >
              <Play />
              {install.status === "failed" ? t("models.retry") : t("models.resume")}
            </Button>
          ) : null}
          {install?.status === "installed" && path ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => void act(() => fetchClient.POST("/api/local-models/installs/{install_id}/verify", path))}
              data-testid="model-verify"
            >
              <ShieldCheck />
              {t("models.verify")}
            </Button>
          ) : null}
          {install && path ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              aria-label={t("models.remove", { name: `${model.name} ${variant.label}` })}
              onClick={() => void act(() => fetchClient.DELETE("/api/local-models/installs/{install_id}", path))}
              data-testid="model-remove"
            >
              {install.status === "installed" ? <Trash2 /> : <X />}
            </Button>
          ) : null}
        </div>
      </div>
      {install ? <InstallState install={install} /> : null}
      {variant.fit.rating === "wont_fit" && !install ? (
        <p className="text-xs text-muted">{variant.fit.reason}</p>
      ) : null}
      {asking ? <LicenseDialog model={model} onAccept={() => start(true)} onCancel={() => setAsking(false)} /> : null}
    </li>
  );
}

/** Settings › Models (M3.4): every local model, its variants rated for this
 * machine, and their downloads. */
export function ModelLibrary() {
  const { t } = useTranslation();
  const { data: models = [] } = $api.useQuery("get", "/api/local-models");
  const [commercialOnly, setCommercialOnly] = useState(false);
  const [kind, setKind] = useState<(typeof KINDS)[number] | null>(null);
  const shown = models.filter(
    (m) => (!commercialOnly || m.license.commercial === "yes") && (kind === null || m.kind === kind),
  );
  const kinds = KINDS.filter((k) => models.some((m) => m.kind === k));
  const installedBytes = models
    .flatMap((m) =>
      Object.values(m.installs)
        .filter((i) => i.status === "installed")
        .map((i) => i.bytes_total),
    )
    .reduce((a, b) => a + b, 0);

  return (
    <div className="flex flex-col gap-3" data-testid="model-library">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t("models.kinds")} className="flex flex-wrap gap-1">
          <button
            type="button"
            aria-pressed={kind === null}
            onClick={() => setKind(null)}
            className={cn(
              "h-7 rounded-full border px-2.5 text-xs",
              kind === null ? "border-ink/60 bg-raised" : "border-line text-muted",
            )}
          >
            {t("models.allKinds")}
          </button>
          {kinds.map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={kind === k}
              onClick={() => setKind(kind === k ? null : k)}
              className={cn(
                "h-7 rounded-full border px-2.5 text-xs",
                kind === k ? "border-ink/60 bg-raised" : "border-line text-muted",
              )}
            >
              {t(`models.kindNames.${k}`)}
            </button>
          ))}
        </div>
        <label className="ml-auto flex cursor-pointer items-center gap-2 text-sm">
          <input
            type="checkbox"
            className="size-4 accent-[var(--tungsten)]"
            checked={commercialOnly}
            onChange={(e) => setCommercialOnly(e.target.checked)}
            data-testid="commercial-only"
          />
          {t("models.commercialOnly")}
        </label>
      </div>
      <p className="text-xs text-muted">{t("models.intro", { size: gigabytes(installedBytes) })}</p>
      <ul className="flex flex-col gap-2">
        {shown.map((model) => (
          <li
            key={model.model_id}
            className="flex flex-col gap-1 rounded-xl border border-line p-3"
            data-testid="library-model"
            data-model={model.model_id}
          >
            <div className="flex flex-wrap items-baseline gap-2">
              <span className="font-medium">{model.name}</span>
              <span className="text-xs text-muted">{model.use}</span>
              <span
                className={cn(
                  "ml-auto rounded-full border px-2 py-px text-[11px]",
                  model.license.commercial === "yes" ? "border-line text-muted" : "border-tungsten/50 text-tungsten",
                )}
                title={model.license.notes ?? undefined}
              >
                {model.license.name}
                {model.license.commercial === "no" ? ` · ${t("models.nonCommercial")}` : ""}
              </span>
            </div>
            <ul>
              {model.variants.map((variant) => (
                <VariantRow key={variant.variant_id} model={model} variant={variant} />
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </div>
  );
}
