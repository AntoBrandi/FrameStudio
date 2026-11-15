import type { TFunction } from "i18next";
import { BadgeCheck, Timer } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { Schemas } from "@/api/client";
import { durationText } from "@/lib/duration";
import { cn } from "@/lib/utils";

type VerifiedOn = Schemas["VerifiedOn"];
type TimeEstimate = Schemas["TimeEstimate"];
/** Frames per second of local video models (backend engines/comfyui/binding.py). */
const FPS = 24;

/** M3.7: the hardware reports in which a variant ran (this tier's first). */
export function VerifiedBadge({ verified }: { verified: VerifiedOn[] }) {
  const { t, i18n } = useTranslation();
  const here = verified.find((v) => v.here);
  const shown = here ?? verified[0];
  if (!shown) return null;
  const date = (value: string) =>
    new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium" }).format(new Date(`${value}T12:00:00`));
  const title = verified
    .map((v) =>
      t("models.verifiedLine", {
        gpu: v.gpu ?? t("machine.tiers.cpu"),
        tier: t(`machine.tiers.${v.tier}`),
        date: date(v.date),
      }),
    )
    .join("\n");
  return (
    <span
      className={cn("inline-flex items-center gap-0.5 text-[11px]", here ? "text-ok" : "text-muted")}
      title={title}
      data-testid="variant-verified"
      data-here={here ? "true" : "false"}
    >
      <BadgeCheck className="size-3" aria-hidden />
      {t("models.verified", { tier: t(`machine.tiers.${shown.tier}`) })}
    </span>
  );
}

/** What a variant's time estimate covers: "1024×1024, 8 steps". */
export function shapeText(t: TFunction, estimate: TimeEstimate): string {
  const size = `${estimate.width}×${estimate.height}`;
  if (estimate.frames > 1) {
    const seconds = Math.round((estimate.frames - 1) / FPS);
    return t("models.clipShape", { size, seconds, steps: estimate.steps });
  }
  return t("models.pictureShape", { size, steps: estimate.steps });
}

/** M3.7: how long the model's default generation takes with this variant here. */
export function TimeChip({ estimate }: { estimate: TimeEstimate | null }) {
  const { t } = useTranslation();
  if (!estimate) return null;
  const time = durationText(t, estimate.seconds);
  return (
    <span
      className="inline-flex items-center gap-0.5 font-mono text-[11px] text-muted"
      title={`${shapeText(t, estimate)}. ${estimate.note}`}
      data-testid="variant-time"
      data-basis={estimate.basis}
    >
      <Timer className="size-3" aria-hidden />
      {t(estimate.frames > 1 ? "models.perClip" : "models.perPicture", { time })}
    </span>
  );
}
