import { CheckCircle2, Circle, ExternalLink, Info } from "lucide-react";
import { useTranslation } from "react-i18next";
import { $api, type Schemas } from "@/api/client";
import { TimeChip, VerifiedBadge } from "@/features/local-models/VariantFacts";
import { cn } from "@/lib/utils";

type Recommendation = Schemas["Recommendation"];
type PackChoice = Schemas["PackChoice"];
type ModelChoice = Schemas["ModelChoice"];
type Rating = Schemas["Fit"]["rating"];

export const RECOMMENDATIONS_KEY = ["get", "/api/setup/recommendations"] as const;

/** A download size for people: MB below 100 MB, then GB. */
export function gigabytes(bytes: number): string {
  if (bytes < 100e6) return `${Math.max(bytes > 0 ? 1 : 0, Math.round(bytes / 1e6))} MB`;
  const gb = bytes / 1e9;
  return gb >= 10 ? `${Math.round(gb)} GB` : `${gb.toFixed(1)} GB`;
}

const RATING_STYLE: Record<Rating, string> = {
  fits: "bg-ok/15 text-ok",
  offload: "bg-daylight/15 text-daylight",
  experimental: "bg-tungsten-soft text-tungsten",
  wont_fit: "bg-danger/15 text-danger",
};

export function FitBadge({ rating, reason }: { rating: Rating; reason?: string }) {
  const { t } = useTranslation();
  return (
    <span
      className={cn("rounded-full px-2 py-px text-[11px] font-medium", RATING_STYLE[rating])}
      title={reason}
      data-rating={rating}
    >
      {t(`setup.ratings.${rating}`)}
    </span>
  );
}

function ModelLine({ choice }: { choice: ModelChoice }) {
  const { t } = useTranslation();
  const license = choice.license;
  return (
    <li className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-sm" data-testid="pack-model">
      <span className="font-medium">{choice.name}</span>
      <span className="font-mono text-[11px] text-muted">{choice.variant.label}</span>
      <FitBadge rating={choice.variant.fit.rating} reason={choice.variant.fit.reason} />
      <VerifiedBadge verified={choice.variant.verified_on} />
      <TimeChip estimate={choice.variant.estimate} />
      {license.commercial !== "yes" ? (
        <a
          href={license.url ?? undefined}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 text-[11px] text-tungsten hover:underline"
          title={license.notes ?? undefined}
        >
          {t(license.commercial === "no" ? "setup.nonCommercial" : "setup.conditional", { name: license.name })}
          <ExternalLink className="size-3" aria-hidden />
        </a>
      ) : null}
      <span className="w-full text-xs text-muted">{choice.variant.fit.reason}</span>
    </li>
  );
}

function PackRow({ pack }: { pack: PackChoice }) {
  const { t } = useTranslation();
  const Icon = pack.preselected ? CheckCircle2 : Circle;
  return (
    <li
      className="flex flex-col gap-2 rounded-xl border border-line p-3"
      data-testid="pack"
      data-pack={pack.id}
      data-preselected={pack.preselected}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Icon className={cn("size-4", pack.preselected ? "text-tungsten" : "text-muted")} aria-hidden />
        <span className="font-medium">{pack.name}</span>
        <FitBadge rating={pack.rating} />
        {pack.preselected ? <span className="text-xs text-tungsten">{t("setup.preselected")}</span> : null}
        <span className="ml-auto font-mono text-xs text-muted">{pack.bytes ? gigabytes(pack.bytes) : "—"}</span>
      </div>
      <p className="text-xs text-muted">{pack.description}</p>
      {pack.models.length ? (
        <ul className="flex flex-col gap-1.5">
          {pack.models.map((choice) => (
            <ModelLine key={choice.model_id} choice={choice} />
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted">{t("setup.nothingFits")}</p>
      )}
      {pack.alternatives.length ? (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted hover:text-ink">
            {t("setup.alternatives", { count: pack.alternatives.length })}
          </summary>
          <ul className="mt-2 flex flex-col gap-1.5">
            {pack.alternatives.map((choice) => (
              <ModelLine key={choice.model_id} choice={choice} />
            ))}
          </ul>
        </details>
      ) : null}
    </li>
  );
}

/** What setup will preselect for this machine (M3.2): packs with the model
 * and variant each installs here, how they fit, and what to connect for the
 * rest. Downloads come with the model library and the setup wizard. */
export function Recommendations({ data }: { data?: Recommendation }) {
  const { t } = useTranslation();
  const query = $api.useQuery("get", "/api/setup/recommendations", {}, { enabled: !data });
  const advice = data ?? query.data;
  if (!advice) return null;
  const recommended = advice.providers.filter((p) => p.recommended);
  return (
    <section className="flex flex-col gap-3" aria-labelledby="recommended-models" data-testid="recommendations">
      <div className="flex flex-wrap items-baseline gap-2">
        <h3 id="recommended-models" className="font-display text-lg font-semibold uppercase tracking-wide">
          {t("setup.title")}
        </h3>
        <span className="text-sm text-muted" data-testid="setup-mode" data-mode={advice.mode}>
          {t(`setup.modes.${advice.mode}`)}
        </span>
      </div>
      <ul className="flex flex-col gap-2">
        {advice.packs.map((pack) => (
          <PackRow key={pack.id} pack={pack} />
        ))}
      </ul>
      <p className={cn("text-sm", !advice.disk_ok && "text-danger")} data-testid="setup-total">
        {t("setup.total", { size: gigabytes(advice.selected_bytes), free: advice.disk_free_gb })}
      </p>
      {recommended.length ? (
        <div className="flex flex-col gap-1 text-sm">
          <span className="text-muted">{t("setup.connect")}</span>
          <ul className="flex flex-col gap-0.5">
            {recommended.map((provider) => (
              <li key={provider.id}>
                <span className="font-medium">{t(`setup.providers.${provider.id}`)}</span>
                <span className="text-muted"> · {provider.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {advice.notes.length ? (
        <ul className="flex flex-col gap-1">
          {advice.notes.map((note) => (
            <li key={note} className="flex items-start gap-2 text-xs text-muted">
              <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              {note}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
