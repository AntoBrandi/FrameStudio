import type { TFunction } from "i18next";

/** "~13 s", "~1.5 min": a duration as estimates show it. */
export function durationText(t: TFunction, seconds: number): string {
  if (seconds < 90) return t("composer.seconds", { seconds: seconds < 10 ? +seconds.toFixed(1) : Math.round(seconds) });
  return t("composer.minutes", { minutes: Math.round((seconds / 60) * 2) / 2 });
}
