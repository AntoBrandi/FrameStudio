import type { AppSettings } from "@/api/client";

/** The setup gate (M3.5): while first-run setup is pending, every page
 * leads to the wizard; skipped or done, the app opens as usual. */
export function needsSetup(settings: Pick<AppSettings, "setup"> | undefined, pathname: string): boolean {
  return settings?.setup === "pending" && pathname !== "/setup";
}
