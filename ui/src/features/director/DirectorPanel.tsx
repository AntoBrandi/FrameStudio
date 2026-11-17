import {
  Bot,
  History,
  ImagePlus,
  LoaderCircle,
  Maximize2,
  Minimize2,
  Plus,
  RotateCcw,
  Send,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { $api } from "@/api/client";
import { Button } from "@/components/ui/button";
import { inputClass, Popover, PopoverContent, PopoverTrigger } from "@/components/ui/misc";
import type { Reference } from "@/features/generate/ReferenceTray";
import { ReferencePicker } from "@/features/generate/ReferencePicker";
import { cn } from "@/lib/utils";
import { type DirectorActions, useDirectorActions, useSession, useSessions } from "./api";
import {
  ApprovalCard,
  GenerationResults,
  PromptCards,
  QuestionCard,
  SeenImages,
  ToolLine,
  UsagePopover,
} from "./cards";
import { blocksOf, isGenerate, type MessageOut, reasoningOf, type SessionDetail, textOf } from "./parts";
import { useDirectorStore } from "./store";

const MAX_PICTURES = 8;

function Reply({
  message,
  session,
  actions,
  onUsePrompt,
}: {
  message: MessageOut;
  session: SessionDetail;
  actions: DirectorActions;
  onUsePrompt?: (text: string) => void;
}) {
  const { t } = useTranslation();
  const reasoning = reasoningOf(message);
  return (
    <div className="flex flex-col gap-2" data-testid="director-reply">
      {reasoning ? (
        <details className="rounded-md border border-line px-2 py-1 text-xs" data-testid="director-reasoning">
          <summary className="cursor-pointer text-muted">{t("director.reasoning")}</summary>
          <p className="mt-1 whitespace-pre-wrap text-muted">{reasoning}</p>
        </details>
      ) : null}
      {blocksOf(textOf(message)).map((block, index) =>
        block.kind === "text" ? (
          <p key={index} className="whitespace-pre-wrap text-sm">
            {block.text}
          </p>
        ) : (
          <PromptCards key={index} items={block.items} onRun={onUsePrompt} />
        ),
      )}
      {message.tool_calls.map((call) => (
        <div key={call.id} className="flex flex-col gap-1.5">
          <ToolLine call={call} />
          {isGenerate(call) && call.status === "done" ? <GenerationResults call={call} /> : null}
          {call.name === "view_image" && call.status === "done" ? <SeenImages call={call} /> : null}
          {call.status === "approval" ? (
            <ApprovalCard
              call={call}
              session={session}
              onDecide={(approve) => void actions.approve(session.id, call.id, approve)}
            />
          ) : null}
          {call.status === "question" ? (
            <QuestionCard
              call={call}
              onAnswer={(answers) =>
                void actions.answer(session.id, call.id, answers === null ? { skip: true } : { answers })
              }
            />
          ) : null}
        </div>
      ))}
    </div>
  );
}

function UserMessage({ message }: { message: MessageOut }) {
  const { t } = useTranslation();
  const images = message.parts.filter((p) => p.type === "image" && p.asset_id);
  const skills = message.parts.filter((p) => p.type === "skill" && p.name);
  return (
    <div className="ml-6 flex flex-col items-end gap-1.5" data-testid="director-user">
      {skills.map((p) => (
        <span
          key={p.name}
          className="flex items-center gap-1 rounded-full border border-tungsten/60 bg-tungsten/10 px-2 py-0.5 text-[11px] text-ink"
          data-testid="director-skill-chip"
        >
          <Sparkles className="size-3 text-tungsten" aria-hidden />
          {t("director.usingSkill", { name: p.name })}
        </span>
      ))}
      {images.length ? (
        <div className="flex flex-wrap justify-end gap-1">
          {images.map((p) => (
            <img
              key={p.asset_id}
              src={`/api/assets/${p.asset_id}/thumb`}
              alt=""
              className="h-14 rounded-md border border-line object-cover"
            />
          ))}
        </div>
      ) : null}
      <p className="whitespace-pre-wrap rounded-lg bg-raised px-3 py-2 text-sm">{textOf(message)}</p>
    </div>
  );
}

function Conversation({
  session,
  actions,
  onUsePrompt,
}: {
  session: SessionDetail;
  actions: DirectorActions;
  onUsePrompt?: (text: string) => void;
}) {
  const { t } = useTranslation();
  const streaming = useDirectorStore((s) => s.streaming[session.id] ?? "");
  const clear = useDirectorStore((s) => s.clear);
  const end = useRef<HTMLDivElement>(null);
  const count = session.messages.length;
  // The stored reply has arrived: the streamed copy goes.
  useEffect(() => clear(session.id), [count, session.id, clear]);
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [count, streaming.length, session.status]);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3" data-testid="director-messages">
      {session.messages.map((message) =>
        message.kind === "user" ? (
          <UserMessage key={message.id} message={message} />
        ) : message.kind === "assistant" ? (
          <Reply key={message.id} message={message} session={session} actions={actions} onUsePrompt={onUsePrompt} />
        ) : message.kind === "notice" ? (
          <p key={message.id} className="text-center text-[11px] text-muted">
            {textOf(message)}
          </p>
        ) : null,
      )}
      {session.status === "running" ? (
        <div className="flex flex-col gap-1" data-testid="director-working">
          {streaming ? <p className="whitespace-pre-wrap text-sm">{streaming}</p> : null}
          <span className="flex items-center gap-1.5 text-xs text-muted">
            <LoaderCircle className="size-3.5 animate-spin" aria-hidden /> {t("director.working")}
          </span>
        </div>
      ) : null}
      {session.status === "error" ? (
        <div
          className="flex items-start gap-2 rounded-lg border border-danger/50 p-2 text-xs"
          role="alert"
          data-testid="director-error"
        >
          <p className="flex-1 text-danger">{session.error}</p>
          <Button size="sm" variant="outline" onClick={() => void actions.retry(session.id)}>
            <RotateCcw /> {t("director.retry")}
          </Button>
        </div>
      ) : null}
      <div ref={end} />
    </div>
  );
}

function Empty() {
  const { t } = useTranslation();
  const { data } = $api.useQuery("get", "/api/llm");
  const model = data?.tasks.find((task) => task.task === "director")?.effective;
  return (
    <div className="flex flex-1 flex-col gap-2 p-4 text-sm" data-testid="director-empty">
      <p>{t("director.intro")}</p>
      <p className="text-muted">{model ? t("director.model", { model }) : t("director.noModel")}</p>
    </div>
  );
}

/** The skills (M6.4): picking one starts the message with /name. */
function SkillMenu({ onPick }: { onPick: (name: string) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { data } = $api.useQuery("get", "/api/director/skills", {}, { enabled: open, staleTime: 10_000 });
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button size="icon" variant="ghost" aria-label={t("director.skills")} data-testid="director-skills">
          <Sparkles />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="flex max-h-96 w-96 flex-col gap-1 overflow-y-auto"
        aria-label={t("director.skills")}
      >
        <h3 className="text-sm font-semibold">{t("director.skills")}</h3>
        <p className="text-[11px] text-muted">{t("director.skillsHint")}</p>
        {(data?.skills ?? []).map((skill) => (
          <button
            key={skill.name}
            type="button"
            className="flex flex-col rounded-md px-2 py-1.5 text-left hover:bg-raised"
            onClick={() => {
              onPick(skill.name);
              setOpen(false);
            }}
            data-testid="director-skill"
          >
            <span className="text-sm">
              <span className="font-mono text-tungsten">/{skill.name}</span>
              {skill.source === "user" ? (
                <span className="ml-1 text-[10px] text-muted">{t("director.yourSkill")}</span>
              ) : null}
            </span>
            <span className="text-xs text-muted">{skill.description}</span>
          </button>
        ))}
        {data?.problems.length ? (
          <div
            className="mt-1 rounded-md border border-danger/40 p-2 text-[11px]"
            data-testid="director-skill-problems"
          >
            {data.problems.map((problem) => (
              <p key={problem.file}>
                <span className="font-mono">{problem.file}</span>: {problem.problems.join("; ")}
              </p>
            ))}
          </div>
        ) : null}
        {data ? (
          <p className="mt-1 break-all text-[11px] text-muted">{t("director.skillsFolder", { folder: data.folder })}</p>
        ) : null}
      </PopoverContent>
    </Popover>
  );
}

function SessionHistory({ projectId, onOpen }: { projectId: string; onOpen: (id: string) => void }) {
  const { t } = useTranslation();
  const { data: archived = [] } = useSessions(projectId, true);
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="icon" variant="ghost" aria-label={t("director.history")} data-testid="director-history">
          <History />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="flex max-h-80 flex-col gap-1 overflow-y-auto" aria-label={t("director.history")}>
        <h3 className="text-sm font-semibold">{t("director.history")}</h3>
        {archived.length ? (
          archived.map((s) => (
            <button
              key={s.id}
              type="button"
              className="truncate rounded-md px-2 py-1 text-left text-sm hover:bg-raised"
              onClick={() => onOpen(s.id)}
            >
              {s.title || t("director.untitled")}
            </button>
          ))
        ) : (
          <p className="text-xs text-muted">{t("director.noHistory")}</p>
        )}
      </PopoverContent>
    </Popover>
  );
}

/** The Director (plan step M6.3): a right panel in a project that expands to
 * the full window, with session tabs, history, the conversation and its cards. */
export function DirectorPanel({
  projectId,
  onClose,
  onUsePrompt,
}: {
  projectId: string;
  onClose: () => void;
  /** Put a proposed prompt in the workspace's composer. */
  onUsePrompt?: (text: string) => void;
}) {
  const { t } = useTranslation();
  const actions = useDirectorActions();
  const { data: sessions = [] } = useSessions(projectId);
  const stored = useDirectorStore((s) => s.active[projectId]);
  const setActive = useDirectorStore((s) => s.setActive);
  const expanded = useDirectorStore((s) => s.expanded);
  const setExpanded = useDirectorStore((s) => s.setExpanded);
  const activeId = sessions.some((s) => s.id === stored) ? stored : (sessions[0]?.id ?? null);
  const { data: session } = useSession(activeId ?? null);
  const [text, setText] = useState("");
  const [pictures, setPictures] = useState<Reference[]>([]);
  const [picking, setPicking] = useState(false);
  const [sending, setSending] = useState(false);
  const running = session?.status === "running";

  const open = async (id: string) => {
    await actions.patch(id, { archived: false });
    setActive(projectId, id);
  };
  const create = async () => {
    const made = await actions.create(projectId);
    if (made) setActive(projectId, made.id);
    return made;
  };
  const close = async (id: string) => {
    await actions.patch(id, { archived: true });
    if (id === activeId) setActive(projectId, null);
  };
  const send = async () => {
    const message = text.trim();
    if (!message || sending || running) return;
    setSending(true);
    try {
      const target = session ?? (await create());
      if (!target) return;
      const sent = await actions.send(
        target.id,
        message,
        pictures.map((p) => p.id),
      );
      if (sent) {
        setText("");
        setPictures([]);
      }
    } finally {
      setSending(false);
    }
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  return (
    <aside
      aria-label={t("studio.director")}
      className={cn(
        "flex flex-col border-l border-line bg-flat",
        expanded ? "fixed inset-0 z-40 w-auto" : "w-96 shrink-0",
      )}
      data-testid="director-panel"
      data-expanded={expanded}
    >
      <div className="flex items-center gap-1 border-b border-line px-3 py-2">
        <Bot className="size-4 text-tungsten" aria-hidden />
        <h2 className="font-display text-lg font-semibold uppercase tracking-wide">{t("studio.director")}</h2>
        {session?.effective_model ? (
          <span
            className="ml-1 truncate rounded-full border border-line px-2 text-[10px] text-muted"
            data-testid="director-model"
          >
            {session.effective_model}
          </span>
        ) : null}
        <div className="ml-auto flex items-center">
          {session ? <UsagePopover session={session} onPatch={(body) => void actions.patch(session.id, body)} /> : null}
          <SessionHistory projectId={projectId} onOpen={(id) => void open(id)} />
          <Button
            size="icon"
            variant="ghost"
            aria-label={t(expanded ? "director.collapse" : "director.expand")}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? <Minimize2 /> : <Maximize2 />}
          </Button>
          <Button size="icon" variant="ghost" aria-label={t("shot.close")} onClick={onClose}>
            <X />
          </Button>
        </div>
      </div>
      <div
        className="flex items-center gap-1 overflow-x-auto border-b border-line px-2 py-1"
        role="tablist"
        aria-label={t("director.sessions")}
      >
        {sessions.map((s) => (
          <div
            key={s.id}
            className={cn(
              "group flex max-w-44 shrink-0 items-center rounded-md text-xs",
              s.id === activeId ? "bg-raised text-ink" : "text-muted hover:text-ink",
            )}
          >
            <button
              type="button"
              role="tab"
              aria-selected={s.id === activeId}
              className="truncate px-2 py-1"
              onClick={() => setActive(projectId, s.id)}
              data-testid="director-tab"
              data-status={s.status}
            >
              {s.waiting ? <span className="mr-1 inline-block size-1.5 rounded-full bg-tungsten align-middle" /> : null}
              {s.title || t("director.untitled")}
            </button>
            <button
              type="button"
              className="px-1 opacity-60 hover:opacity-100"
              aria-label={t("director.closeSession", { title: s.title || t("director.untitled") })}
              onClick={() => void close(s.id)}
            >
              <X className="size-3" />
            </button>
          </div>
        ))}
        <Button
          size="icon"
          variant="ghost"
          aria-label={t("director.newSession")}
          onClick={() => void create()}
          data-testid="director-new"
        >
          <Plus />
        </Button>
      </div>
      {session ? <Conversation session={session} actions={actions} onUsePrompt={onUsePrompt} /> : <Empty />}
      <div className="flex flex-col gap-2 border-t border-line p-2">
        {pictures.length ? (
          <div className="flex flex-wrap gap-1" data-testid="director-attached">
            {pictures.map((p) => (
              <span key={p.id} className="relative">
                <img
                  src={p.thumb ?? undefined}
                  alt={p.name ?? ""}
                  className="h-10 rounded border border-line object-cover"
                />
                <button
                  type="button"
                  className="absolute -right-1 -top-1 rounded-full bg-black/70 p-0.5 text-white"
                  aria-label={t("director.removePicture")}
                  onClick={() => setPictures(pictures.filter((x) => x.id !== p.id))}
                >
                  <X className="size-2.5" />
                </button>
              </span>
            ))}
          </div>
        ) : null}
        <div className="flex items-end gap-1.5">
          <SkillMenu onPick={(name) => setText((current) => `/${name} ${current.replace(/^\/[\w-]+\s*/, "")}`)} />
          <Button size="icon" variant="ghost" aria-label={t("director.attach")} onClick={() => setPicking(true)}>
            <ImagePlus />
          </Button>
          <textarea
            className={cn(inputClass, "h-auto max-h-48 min-h-9 flex-1 resize-none py-2")}
            rows={Math.min(8, Math.max(1, text.split("\n").length))}
            value={text}
            placeholder={t("director.placeholder")}
            aria-label={t("director.message")}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
            data-testid="director-input"
          />
          {running ? (
            <Button
              size="icon"
              variant="outline"
              aria-label={t("director.stop")}
              onClick={() => session && void actions.cancel(session.id)}
            >
              <Square />
            </Button>
          ) : (
            <Button
              size="icon"
              variant="primary"
              aria-label={t("director.send")}
              disabled={!text.trim() || sending}
              onClick={() => void send()}
            >
              <Send />
            </Button>
          )}
        </div>
        {session?.waiting ? <p className="text-[11px] text-muted">{t("director.waitingHint")}</p> : null}
      </div>
      <ReferencePicker
        open={picking}
        onOpenChange={setPicking}
        taken={pictures.map((p) => p.id)}
        room={MAX_PICTURES - pictures.length}
        kinds={["image", "video"]}
        labels={{ title: t("director.attachTitle"), hint: t("director.attachHint") }}
        onAdd={(added) => setPictures([...pictures, ...added].slice(0, MAX_PICTURES))}
      />
    </aside>
  );
}
