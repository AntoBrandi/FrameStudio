import { Bot, Check, Clapperboard, Film, ImagePlus, LayoutPanelTop, LoaderCircle, Play, X } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { inputClass, Popover, PopoverContent, PopoverTrigger } from "@/components/ui/misc";
import { cn } from "@/lib/utils";
import {
  type BatchEstimate,
  roughCut,
  type Shot,
  slotPicture,
  type StoryboardActions,
  useStoryboard,
  useStoryboardActions,
} from "./api";
import { RoughCut } from "./RoughCut";

const ACTIVE = new Set(["queued", "running"]);

function money(estimate: BatchEstimate): string {
  const parts: string[] = [];
  if (estimate.cost_usd != null) parts.push(`$${estimate.cost_usd.toFixed(estimate.cost_usd < 0.1 ? 3 : 2)}`);
  if (estimate.seconds != null) parts.push(`~${Math.round(estimate.seconds)} s`);
  return parts.join(" · ");
}

/** A batch action priced before it starts: the button opens the estimate,
 * Confirm runs it. */
function BatchButton({
  label,
  testId,
  icon,
  estimate,
  run,
  children,
}: {
  label: string;
  testId: string;
  icon: React.ReactNode;
  estimate: () => Promise<BatchEstimate | null>;
  run: () => Promise<unknown>;
  children?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [quote, setQuote] = useState<BatchEstimate | null>(null);
  const [busy, setBusy] = useState(false);
  const toggle = async (next: boolean) => {
    setOpen(next);
    setQuote(null);
    if (next) setQuote(await estimate());
  };
  return (
    <Popover open={open} onOpenChange={(next) => void toggle(next)}>
      <PopoverTrigger asChild>
        <Button size="sm" variant="outline" data-testid={testId}>
          {icon} {label}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="flex flex-col gap-2 text-sm" aria-label={label} data-testid={`${testId}-confirm`}>
        {children}
        {quote ? (
          <>
            <p className="font-medium">{quote.summary}</p>
            {quote.ok ? (
              <p className="font-mono text-xs text-muted">{money(quote) || t("storyboard.free")}</p>
            ) : (
              <ul className="list-disc pl-4 text-xs text-danger">
                {quote.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            )}
            <Button
              size="sm"
              variant="primary"
              disabled={!quote.ok || busy}
              onClick={async () => {
                setBusy(true);
                await run();
                setBusy(false);
                setOpen(false);
              }}
            >
              {t("storyboard.start")}
            </Button>
          </>
        ) : (
          <LoaderCircle className="size-4 animate-spin text-muted" aria-label={t("storyboard.pricing")} />
        )}
      </PopoverContent>
    </Popover>
  );
}

function EditableText({
  value,
  label,
  multiline,
  onSave,
  className,
}: {
  value: string;
  label: string;
  multiline?: boolean;
  onSave: (value: string) => void;
  className?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  if (!editing) {
    return (
      <button
        type="button"
        className={cn("w-full rounded px-1 text-left hover:bg-raised", className)}
        onClick={() => {
          setDraft(value);
          setEditing(true);
        }}
        aria-label={label}
      >
        {value || <span className="text-muted">—</span>}
      </button>
    );
  }
  const save = () => {
    setEditing(false);
    if (draft.trim() && draft.trim() !== value) onSave(draft.trim());
  };
  return multiline ? (
    <textarea
      autoFocus
      className={cn(inputClass, "h-auto min-h-16 w-full py-1.5")}
      value={draft}
      aria-label={label}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={save}
    />
  ) : (
    <input
      autoFocus
      className={cn(inputClass, "w-full")}
      value={draft}
      aria-label={label}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={save}
      onKeyDown={(e) => e.key === "Enter" && save()}
    />
  );
}

function ShotCard({ shot, number, actions }: { shot: Shot; number: string; actions: StoryboardActions }) {
  const { t } = useTranslation();
  const picture = slotPicture(shot);
  const clip = [...shot.clips].reverse().find((c) => c.status === "succeeded" && c.asset);
  const working = shot.keyframes.some((k) => ACTIVE.has(k.status)) || shot.clips.some((c) => ACTIVE.has(c.status));
  return (
    <article
      className="flex flex-col gap-2 rounded-xl border border-line bg-flat p-2.5"
      data-testid="storyboard-shot"
      data-status={shot.status}
      aria-label={`${number} ${shot.title}`}
    >
      <header className="flex items-center gap-2">
        <span className="font-mono text-xs text-tungsten">{number}</span>
        <span className="min-w-0 flex-1 truncate text-sm font-medium" title={shot.title}>
          {shot.title}
        </span>
        <span className="font-mono text-[10px] uppercase tracking-wider text-muted" data-testid="storyboard-status">
          {t(`shots.states.${shot.status}`)}
        </span>
      </header>
      <div
        className="relative aspect-video overflow-hidden rounded-md border border-line bg-stage"
        data-testid="keyframe-slot"
      >
        {clip?.asset ? (
          <video
            src={clip.asset.url}
            poster={clip.asset.poster_url ?? undefined}
            muted
            loop
            playsInline
            controls
            className="size-full object-cover"
            data-testid="storyboard-clip"
          />
        ) : picture ? (
          <img
            src={picture}
            alt={shot.title}
            className={cn("size-full object-cover", !shot.keyframe_id && "opacity-60")}
          />
        ) : (
          <div className="flex size-full items-center justify-center text-xs text-muted">
            <Clapperboard className="mr-1 size-4" aria-hidden /> {t("storyboard.noKeyframe")}
          </div>
        )}
        {working ? (
          <span className="absolute right-1.5 top-1.5 flex items-center gap-1 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white">
            <LoaderCircle className="size-3 animate-spin" aria-hidden /> {t("storyboard.working")}
          </span>
        ) : null}
        {shot.duration ? (
          <span className="absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 font-mono text-[10px] text-white">
            {shot.duration} s
          </span>
        ) : null}
      </div>
      {shot.keyframes.length ? (
        <div className="flex gap-1.5 overflow-x-auto pb-1" role="group" aria-label={t("storyboard.keyframes")}>
          {shot.keyframes.map((k) =>
            k.asset ? (
              <div
                key={k.id}
                className="relative shrink-0"
                data-testid="storyboard-keyframe"
                data-approved={k.asset.id === shot.keyframe_id}
              >
                <img
                  src={k.asset.thumb_url ?? undefined}
                  alt=""
                  className={cn(
                    "h-12 w-20 rounded border-2 object-cover",
                    k.asset.id === shot.keyframe_id ? "border-tungsten" : "border-transparent",
                  )}
                />
                <div className="absolute inset-x-0 bottom-0 flex justify-between p-0.5">
                  <button
                    type="button"
                    className="rounded-full bg-black/70 p-0.5 text-white hover:bg-ok"
                    aria-label={t("storyboard.approve")}
                    aria-pressed={k.asset.id === shot.keyframe_id}
                    onClick={() => void actions.approve(shot.id, k.asset!.id === shot.keyframe_id ? null : k.asset!.id)}
                  >
                    <Check className="size-3" />
                  </button>
                  <button
                    type="button"
                    className="rounded-full bg-black/70 p-0.5 text-white hover:bg-danger"
                    aria-label={t("storyboard.reject")}
                    onClick={() => void actions.reject(shot.id, k.asset!.id)}
                  >
                    <X className="size-3" />
                  </button>
                </div>
              </div>
            ) : (
              <div key={k.id} className="flex h-12 w-20 shrink-0 items-center justify-center rounded bg-stage">
                <LoaderCircle className="size-3.5 animate-spin text-muted" aria-label={t("storyboard.working")} />
              </div>
            ),
          )}
        </div>
      ) : null}
      <EditableText
        value={shot.prompt}
        label={t("storyboard.editPrompt", { title: shot.title })}
        multiline
        className="text-xs"
        onSave={(prompt) => void actions.patch(shot.id, { prompt })}
      />
      {shot.notes ? <p className="px-1 text-[11px] italic text-muted">{shot.notes}</p> : null}
      <div className="flex flex-wrap gap-1">
        {shot.status === "planned" || shot.status === "choose" || shot.status === "failed" ? (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => void actions.makeKeyframes(1, [shot.id])}
            data-testid="shot-keyframes"
          >
            <ImagePlus /> {t(shot.status === "planned" ? "storyboard.makeKeyframe" : "storyboard.moreKeyframes")}
          </Button>
        ) : null}
        {shot.status === "approved" || shot.status === "done" ? (
          <Button size="sm" variant="ghost" onClick={() => void actions.animate([shot.id])} data-testid="shot-animate">
            <Film /> {t(shot.status === "done" ? "storyboard.animateAgain" : "storyboard.animate")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

/** The storyboard (plan step M6.5): scenes of shots with their keyframes,
 * clips and status; keyframes in a batch, approve or reject, animate the
 * approved ones, play the rough cut. */
export function StoryboardView({ projectId, onOpenDirector }: { projectId: string; onOpenDirector: () => void }) {
  const { t } = useTranslation();
  const { data: board } = useStoryboard(projectId);
  const actions = useStoryboardActions(projectId);
  const [playing, setPlaying] = useState(false);
  const [count, setCount] = useState(1);
  if (!board) return null;
  const shots = board.scenes.flatMap((s) => s.shots);
  const cut = roughCut(board);
  if (!board.scenes.length) {
    return (
      <div className="mx-auto flex max-w-xl flex-col items-start gap-3 px-6 py-16" data-testid="storyboard-empty">
        <LayoutPanelTop className="size-8 text-muted" aria-hidden />
        <h2 className="font-display text-2xl font-bold uppercase">{t("studio.storyboard")}</h2>
        <p className="text-muted">{t("storyboard.empty")}</p>
        <Button variant="primary" onClick={onOpenDirector}>
          <Bot /> {t("storyboard.askDirector")}
        </Button>
      </div>
    );
  }
  const planned = shots.filter((s) => s.status === "planned").length;
  const approved = shots.filter((s) => s.status === "approved").length;
  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="storyboard">
      <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
        <h2 className="font-display text-xl font-semibold uppercase tracking-wide">{t("studio.storyboard")}</h2>
        <span className="text-xs text-muted" data-testid="storyboard-counts">
          {t("storyboard.counts", { scenes: board.scenes.length, shots: shots.length, planned, approved })}
        </span>
        <div className="ml-auto flex flex-wrap gap-2">
          <BatchButton
            label={t("storyboard.makeKeyframes")}
            testId="storyboard-keyframes"
            icon={<ImagePlus />}
            estimate={() => actions.estimateKeyframes(count)}
            run={() => actions.makeKeyframes(count)}
          >
            <label className="flex items-center gap-2 text-xs">
              {t("storyboard.perShot")}
              <select
                className={cn(inputClass, "h-7")}
                value={count}
                onChange={(e) => setCount(Number(e.target.value))}
              >
                {[1, 2, 3, 4].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
          </BatchButton>
          <BatchButton
            label={t("storyboard.animateApproved")}
            testId="storyboard-animate"
            icon={<Film />}
            estimate={() => actions.estimateAnimation()}
            run={() => actions.animate()}
          />
          <Button
            size="sm"
            variant="primary"
            onClick={() => setPlaying(true)}
            data-testid="storyboard-play"
            disabled={!cut.length}
          >
            <Play /> {t("storyboard.play", { count: cut.length })}
          </Button>
        </div>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto p-4">
        {board.scenes.map((scene, sceneIndex) => (
          <section
            key={scene.id}
            className="flex flex-col gap-2"
            data-testid="storyboard-scene"
            aria-label={scene.title}
          >
            <div>
              <h3 className="font-display text-lg font-semibold uppercase">
                <span className="mr-2 font-mono text-sm text-muted">{sceneIndex + 1}</span>
                {scene.title}
              </h3>
              {scene.summary ? <p className="line-clamp-2 text-xs text-muted">{scene.summary}</p> : null}
            </div>
            <div className="grid grid-cols-[repeat(auto-fill,minmax(15rem,1fr))] gap-3">
              {scene.shots.map((shot, shotIndex) => (
                <ShotCard key={shot.id} shot={shot} number={`${sceneIndex + 1}.${shotIndex + 1}`} actions={actions} />
              ))}
            </div>
          </section>
        ))}
      </div>
      <RoughCut items={cut} open={playing} onOpenChange={setPlaying} />
    </div>
  );
}
