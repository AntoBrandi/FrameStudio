import { Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { useEffect, useReducer, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/misc";
import type { CutItem } from "./api";

interface State {
  index: number;
  /** Seconds into the current item, and how far it is (0..1). */
  elapsed: number;
  fraction: number;
  playing: boolean;
}

type Action =
  | { type: "tick"; seconds: number }
  | { type: "go"; index: number }
  | { type: "ended" }
  | { type: "toggle" }
  | { type: "time"; fraction: number };

/** Playback as a pure step function, so it is tested without a browser. */
export function step(items: CutItem[], state: State, action: Action): State {
  const next = (index: number): State =>
    index >= items.length
      ? { ...state, elapsed: 0, fraction: 1, playing: false }
      : { ...state, index: Math.max(0, index), elapsed: 0, fraction: 0 };
  switch (action.type) {
    case "go":
      return next(Math.min(action.index, items.length - 1));
    case "ended":
      return next(state.index + 1);
    case "toggle":
      return { ...state, playing: !state.playing };
    case "time":
      return { ...state, fraction: action.fraction };
    case "tick": {
      const item = items[state.index];
      if (!state.playing || item?.kind !== "still") return state;
      const elapsed = state.elapsed + action.seconds;
      if (elapsed >= item.seconds) return next(state.index + 1);
      return { ...state, elapsed, fraction: elapsed / Math.max(item.seconds, 0.1) };
    }
  }
}

const START: State = { index: 0, elapsed: 0, fraction: 0, playing: true };

function Player({ items }: { items: CutItem[] }) {
  const { t } = useTranslation();
  const [state, dispatch] = useReducer((s: State, a: Action) => step(items, s, a), START);
  const video = useRef<HTMLVideoElement>(null);
  const item = items[state.index];
  const last = state.index >= items.length - 1;

  // Stills run on a clock; clips report their own time and end.
  useEffect(() => {
    if (!state.playing || item?.kind !== "still") return;
    const tick = window.setInterval(() => dispatch({ type: "tick", seconds: 0.1 }), 100);
    return () => window.clearInterval(tick);
  }, [state.playing, item]);
  useEffect(() => {
    const element = video.current;
    if (!element) return;
    if (state.playing) void element.play?.()?.catch(() => undefined);
    else element.pause?.();
  }, [state.playing, item]);

  if (!item) {
    return (
      <p className="mt-2 text-sm text-muted" data-testid="rough-cut-empty">
        {t("storyboard.nothingToPlay")}
      </p>
    );
  }
  return (
    <div className="mt-2 flex flex-col gap-2">
      <div
        className="relative aspect-video overflow-hidden rounded-lg bg-black"
        data-testid="rough-cut-frame"
        data-kind={item.kind}
        data-shot={item.shot.id}
      >
        {item.kind === "clip" ? (
          <video
            key={item.url}
            ref={video}
            src={item.url}
            autoPlay={state.playing}
            playsInline
            className="size-full object-contain"
            onEnded={() => dispatch({ type: "ended" })}
            onTimeUpdate={(e) => {
              const { currentTime, duration } = e.currentTarget;
              if (duration) dispatch({ type: "time", fraction: currentTime / duration });
            }}
          />
        ) : (
          <img key={item.url} src={item.url} alt={item.shot.title} className="size-full object-contain" />
        )}
        <span className="absolute left-2 top-2 rounded bg-black/70 px-2 py-0.5 font-mono text-[11px] text-white">
          {item.number} · {item.shot.title}
        </span>
      </div>
      <Progress value={state.fraction} label={t("storyboard.progress")} />
      <div className="flex items-center gap-2">
        <Button
          size="icon"
          variant="ghost"
          aria-label={t("storyboard.previous")}
          disabled={state.index === 0}
          onClick={() => dispatch({ type: "go", index: state.index - 1 })}
        >
          <SkipBack />
        </Button>
        <Button
          size="icon"
          variant="secondary"
          aria-label={t(state.playing ? "storyboard.pause" : "storyboard.play")}
          onClick={() => dispatch({ type: "toggle" })}
        >
          {state.playing ? <Pause /> : <Play />}
        </Button>
        <Button
          size="icon"
          variant="ghost"
          aria-label={t("storyboard.next")}
          disabled={last}
          onClick={() => dispatch({ type: "go", index: state.index + 1 })}
        >
          <SkipForward />
        </Button>
        <span className="text-xs text-muted" data-testid="rough-cut-position">
          {t("storyboard.position", { index: state.index + 1, total: items.length })} · {item.scene}
        </span>
        <span className="ml-auto text-xs text-muted">
          {t(item.kind === "clip" ? "storyboard.clip" : "storyboard.still")}
        </span>
      </div>
    </div>
  );
}

/** The storyboard played in order (plan step M6.5): clips to their end,
 * approved keyframes as stills for the shot's planned length. */
export function RoughCut({
  items,
  open,
  onOpenChange,
}: {
  items: CutItem[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(96vw,64rem)] p-3" closeLabel={t("shot.close")} data-testid="rough-cut">
        <DialogTitle className="text-base">{t("storyboard.roughCut")}</DialogTitle>
        <DialogDescription className="sr-only">{t("storyboard.roughCutHint")}</DialogDescription>
        {open ? <Player items={items} /> : null}
      </DialogContent>
    </Dialog>
  );
}
