import { useQueries } from "@tanstack/react-query";
import {
  Ban,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleDollarSign,
  Copy,
  Gauge,
  LoaderCircle,
  Pencil,
  Play,
  Wrench,
  X,
} from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { $api, type GenerationOut } from "@/api/client";
import { Button } from "@/components/ui/button";
import { inputClass, Popover, PopoverContent, PopoverTrigger, Progress } from "@/components/ui/misc";
import { useJobs } from "@/features/jobs/JobTray";
import { cn } from "@/lib/utils";
import {
  BUSY,
  FAILED,
  formatEstimate,
  formatSeconds,
  formatTokens,
  formatUsd,
  generationIds,
  type SessionOut,
  type ToolCallOut,
} from "./parts";

// ---------------------------------------------------------------- prompts

/** Numbered prompts the Director proposes: copy, edit, or run in the composer. */
export function PromptCards({
  items,
  onRun,
}: {
  items: { n: number; text: string }[];
  onRun?: (text: string) => void;
}) {
  return (
    <ol className="flex flex-col gap-1.5" data-testid="director-prompts">
      {items.map((item) => (
        <PromptCard key={`${item.n}:${item.text}`} n={item.n} text={item.text} onRun={onRun} />
      ))}
    </ol>
  );
}

function PromptCard({ n, text, onRun }: { n: number; text: string; onRun?: (text: string) => void }) {
  const { t } = useTranslation();
  const [value, setValue] = useState(text);
  const [editing, setEditing] = useState(false);
  const copy = () =>
    void navigator.clipboard
      ?.writeText(value)
      .then(() => toast.success(t("director.copied")))
      .catch(() => toast.error(t("director.copyFailed")));
  return (
    <li className="flex flex-col gap-1.5 rounded-lg border border-line bg-stage p-2" data-testid="director-prompt">
      <div className="flex gap-2">
        <span className="font-mono text-xs text-tungsten">{n}</span>
        {editing ? (
          <textarea
            className={cn(inputClass, "h-auto min-h-16 flex-1 py-1.5")}
            value={value}
            aria-label={t("director.editPrompt", { n })}
            onChange={(e) => setValue(e.target.value)}
          />
        ) : (
          <p className="flex-1 whitespace-pre-wrap text-sm">{value}</p>
        )}
      </div>
      <div className="flex justify-end gap-1">
        <Button size="sm" variant="ghost" onClick={copy} aria-label={t("director.copy", { n })}>
          <Copy /> {t("director.copyShort")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setEditing(!editing)}
          aria-label={t(editing ? "director.doneEditing" : "director.edit", { n })}
        >
          {editing ? <Check /> : <Pencil />} {t(editing ? "director.doneShort" : "director.editShort")}
        </Button>
        {onRun ? (
          <Button size="sm" variant="outline" onClick={() => onRun(value)} aria-label={t("director.run", { n })}>
            <Play /> {t("director.runShort")}
          </Button>
        ) : null}
      </div>
    </li>
  );
}

// ---------------------------------------------------------------- tool activity

function StatusIcon({ status }: { status: string }) {
  if (BUSY.has(status)) return <LoaderCircle className="size-3.5 animate-spin text-muted" aria-hidden />;
  if (status === "done") return <Check className="size-3.5 text-ok" aria-hidden />;
  if (FAILED.has(status)) return <X className="size-3.5 text-danger" aria-hidden />;
  return <Wrench className="size-3.5 text-tungsten" aria-hidden />;
}

/** One line per tool call, opening to its arguments and result. */
export function ToolLine({ call }: { call: ToolCallOut }) {
  const { t } = useTranslation();
  const label = t(`director.tools.${call.name}`, { defaultValue: call.name });
  return (
    <details className="group rounded-md text-xs" data-testid="director-tool" data-status={call.status}>
      <summary className="flex cursor-pointer list-none items-center gap-1.5 py-0.5 text-muted hover:text-ink">
        <StatusIcon status={call.status} />
        <span className="truncate">{label}</span>
        <span className="ml-auto shrink-0 font-mono text-[10px] uppercase tracking-wider">
          {t(`director.callStatus.${call.status}`)}
        </span>
      </summary>
      <div className="mt-1 flex flex-col gap-1 rounded-md bg-stage p-2 font-mono text-[11px]">
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all">
          {JSON.stringify(call.arguments, null, 1)}
        </pre>
        {call.error ? <p className="whitespace-pre-wrap text-danger">{call.error}</p> : null}
        {call.result ? (
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all text-muted">
            {JSON.stringify(call.result, null, 1)}
          </pre>
        ) : null}
      </div>
    </details>
  );
}

// ---------------------------------------------------------------- results

const ACTIVE = new Set(["queued", "running"]);

/** What a generate call made, with live progress until it is done. */
export function GenerationResults({ call }: { call: ToolCallOut }) {
  const { t } = useTranslation();
  const ids = generationIds(call);
  const { data: jobs = [] } = useJobs();
  const queries = useQueries({
    queries: ids.map((id) => ({
      ...$api.queryOptions("get", "/api/generations/{generation_id}", { params: { path: { generation_id: id } } }),
      refetchInterval: (query: { state: { data?: GenerationOut } }) =>
        !query.state.data || ACTIVE.has(query.state.data.status) ? 1000 : false,
    })),
  });
  if (!ids.length) return null;
  return (
    <div className="grid grid-cols-2 gap-1.5" data-testid="director-results">
      {queries.map((query, index) => {
        const generation = query.data;
        const job = jobs.find((j) => j.id === generation?.job_id);
        const asset = generation?.asset;
        return (
          <div
            key={ids[index]}
            className="relative aspect-video overflow-hidden rounded-md border border-line bg-stage"
            data-testid="director-result"
            data-status={generation?.status ?? "queued"}
          >
            {asset?.thumb_url ? (
              <img src={asset.thumb_url} alt={generation?.prompt ?? ""} className="size-full object-cover" />
            ) : generation && !ACTIVE.has(generation.status) ? (
              <p className="p-2 text-xs text-danger">{generation.error_message ?? t(`director.genStatus.failed`)}</p>
            ) : (
              <div className="flex size-full flex-col justify-end gap-1 p-2">
                <span className="text-[10px] text-muted">
                  {t(`director.genStatus.${generation?.status === "running" ? "running" : "queued"}`)}
                </span>
                <Progress value={job?.state === "running" ? job.progress : 0.05} label={t("director.progress")} />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Pictures the Director looked at (view_image). */
export function SeenImages({ call }: { call: ToolCallOut }) {
  const { t } = useTranslation();
  if (!call.images.length) return null;
  return (
    <div className="flex gap-1.5" data-testid="director-seen">
      {call.images.map((id) => (
        <img
          key={id}
          src={`/api/assets/${id}/thumb`}
          alt={t("director.looked")}
          className="h-16 rounded-md border border-line object-cover"
        />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- approval

export function ApprovalCard({
  call,
  session,
  onDecide,
}: {
  call: ToolCallOut;
  session: SessionOut;
  onDecide: (approve: boolean) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const estimate = call.estimate;
  const prompt = typeof call.arguments.prompt === "string" ? call.arguments.prompt : null;
  const decide = (approve: boolean) => {
    setBusy(true);
    onDecide(approve);
  };
  return (
    <section
      className="flex flex-col gap-2 rounded-lg border-[1.5px] border-ink bg-flat p-3"
      aria-label={t("director.approvalTitle")}
      data-testid="director-approval"
    >
      <header className="flex items-center gap-2">
        <CircleDollarSign className="size-4 text-tungsten" aria-hidden />
        <h3 className="text-sm font-semibold">{estimate?.summary || t(`director.tools.${call.name}`)}</h3>
      </header>
      {prompt ? <p className="line-clamp-4 text-sm">{prompt}</p> : null}
      <dl className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-xs">
        <dt className="text-muted">{t("director.estimate")}</dt>
        <dd className="font-mono" data-testid="approval-estimate">
          {formatEstimate(estimate) || t("director.free")}
        </dd>
        <dt className="text-muted">{t("director.left")}</dt>
        <dd className="font-mono">
          {formatUsd(Math.max(session.usage.remaining_usd, 0))} ·{" "}
          {formatSeconds(Math.max(session.usage.remaining_gpu_minutes, 0) * 60)} GPU
        </dd>
      </dl>
      <div className="flex justify-end gap-2">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => decide(false)}>
          <Ban /> {t("director.decline")}
        </Button>
        <Button size="sm" variant="primary" disabled={busy} onClick={() => decide(true)}>
          <Check /> {t("director.approve")}
        </Button>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- questions

interface Question {
  question: string;
  options?: string[];
  multiple?: boolean;
  free_text?: boolean;
}

export interface AnswerValue {
  question: string;
  choices: string[];
  text: string;
}

/** The Director's questions, one page each: options, free text, Skip, Submit. */
export function QuestionCard({
  call,
  onAnswer,
}: {
  call: ToolCallOut;
  onAnswer: (answers: AnswerValue[] | null) => void;
}) {
  const { t } = useTranslation();
  const questions = (call.arguments.questions as Question[] | undefined) ?? [];
  const title = typeof call.arguments.title === "string" ? call.arguments.title : null;
  const [page, setPage] = useState(0);
  const [answers, setAnswers] = useState<Record<number, AnswerValue>>({});
  const [busy, setBusy] = useState(false);
  const question = questions[page];
  if (!question) return null;
  const current = answers[page] ?? { question: question.question, choices: [], text: "" };
  const set = (value: Partial<AnswerValue>) => setAnswers({ ...answers, [page]: { ...current, ...value } });
  const toggle = (option: string) => {
    const on = current.choices.includes(option);
    if (question.multiple)
      set({ choices: on ? current.choices.filter((c) => c !== option) : [...current.choices, option] });
    else set({ choices: on ? [] : [option] });
  };
  const last = page === questions.length - 1;
  const submit = () => {
    setBusy(true);
    onAnswer(Object.values(answers).filter((a) => a.choices.length || a.text.trim()));
  };
  return (
    <section
      className="flex flex-col gap-2 rounded-lg border-[1.5px] border-ink bg-flat p-3"
      aria-label={title ?? t("director.questionTitle")}
      data-testid="director-question"
    >
      <header className="flex items-center gap-2">
        <h3 className="flex-1 text-sm font-semibold">{title ?? t("director.questionTitle")}</h3>
        {questions.length > 1 ? (
          <span className="font-mono text-[10px] text-muted" data-testid="question-page">
            {t("director.page", { page: page + 1, total: questions.length })}
          </span>
        ) : null}
      </header>
      <p className="text-sm">{question.question}</p>
      {question.options?.length ? (
        <div
          className="flex flex-col gap-1"
          role={question.multiple ? "group" : "radiogroup"}
          aria-label={question.question}
        >
          {question.options.map((option) => {
            const on = current.choices.includes(option);
            return (
              <button
                key={option}
                type="button"
                role={question.multiple ? "checkbox" : "radio"}
                aria-checked={on}
                onClick={() => toggle(option)}
                className={cn(
                  "rounded-full border px-3 py-1 text-left text-xs",
                  on ? "border-tungsten bg-tungsten/15 text-ink" : "border-line text-muted hover:text-ink",
                )}
              >
                {option}
              </button>
            );
          })}
        </div>
      ) : null}
      {question.free_text !== false ? (
        <input
          className={inputClass}
          value={current.text}
          placeholder={t("director.answerPlaceholder")}
          aria-label={t("director.answerLabel")}
          onChange={(e) => set({ text: e.target.value })}
          onKeyDown={(e) => {
            if (e.key === "Enter" && last) submit();
          }}
        />
      ) : null}
      <div className="flex items-center gap-2">
        {questions.length > 1 ? (
          <>
            <Button
              size="icon"
              variant="ghost"
              disabled={page === 0}
              onClick={() => setPage(page - 1)}
              aria-label={t("director.previous")}
            >
              <ChevronLeft />
            </Button>
            <Button
              size="icon"
              variant="ghost"
              disabled={last}
              onClick={() => setPage(page + 1)}
              aria-label={t("director.nextQuestion")}
            >
              <ChevronRight />
            </Button>
          </>
        ) : null}
        <Button
          size="sm"
          variant="ghost"
          className="ml-auto"
          disabled={busy}
          onClick={() => {
            setBusy(true);
            onAnswer(null);
          }}
        >
          {t("director.skip")}
        </Button>
        {last ? (
          <Button size="sm" variant="primary" disabled={busy} onClick={submit}>
            {t("director.submit")}
          </Button>
        ) : (
          <Button size="sm" variant="primary" onClick={() => setPage(page + 1)}>
            {t("director.next")}
          </Button>
        )}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- usage

export function UsagePopover({
  session,
  onPatch,
}: {
  session: SessionOut;
  onPatch: (body: { budget_usd?: number; budget_gpu_minutes?: number; auto_approve?: boolean }) => void;
}) {
  const { t } = useTranslation();
  const usage = session.usage;
  const spent = usage.llm_cost_usd + usage.generation_cost_usd;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="sm" variant="ghost" aria-label={t("director.usage")} data-testid="director-usage">
          <Gauge /> <span className="font-mono">{formatUsd(spent)}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent className="flex flex-col gap-3 text-sm" aria-label={t("director.usage")}>
        <h3 className="font-semibold">{t("director.usage")}</h3>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs" data-testid="usage-facts">
          <dt className="text-muted">{t("director.tokens")}</dt>
          <dd className="font-mono">
            {t("director.tokensInOut", {
              input: formatTokens(
                (usage.tokens.input_tokens ?? 0) +
                  (usage.tokens.cache_read_tokens ?? 0) +
                  (usage.tokens.cache_write_tokens ?? 0),
              ),
              output: formatTokens(usage.tokens.output_tokens ?? 0),
            })}
          </dd>
          <dt className="text-muted">{t("director.modelCost")}</dt>
          <dd className="font-mono">{formatUsd(usage.llm_cost_usd)}</dd>
          <dt className="text-muted">{t("director.generationCost")}</dt>
          <dd className="font-mono">{formatUsd(usage.generation_cost_usd)}</dd>
          <dt className="text-muted">{t("director.gpuTime")}</dt>
          <dd className="font-mono">{formatSeconds(usage.gpu_seconds)}</dd>
          <dt className="text-muted">{t("director.left")}</dt>
          <dd className="font-mono">
            {formatUsd(Math.max(usage.remaining_usd, 0))} ·{" "}
            {formatSeconds(Math.max(usage.remaining_gpu_minutes, 0) * 60)} GPU
          </dd>
        </dl>
        <div className="grid grid-cols-2 gap-2">
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted">{t("director.budgetUsd")}</span>
            <input
              type="number"
              min={0}
              step={0.5}
              className={inputClass}
              defaultValue={session.budget_usd}
              onBlur={(e) => {
                const value = Number(e.target.value);
                if (Number.isFinite(value) && value >= 0 && value !== session.budget_usd)
                  onPatch({ budget_usd: value });
              }}
            />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted">{t("director.budgetGpu")}</span>
            <input
              type="number"
              min={0}
              step={5}
              className={inputClass}
              defaultValue={session.budget_gpu_minutes}
              onBlur={(e) => {
                const value = Number(e.target.value);
                if (Number.isFinite(value) && value >= 0 && value !== session.budget_gpu_minutes)
                  onPatch({ budget_gpu_minutes: value });
              }}
            />
          </label>
        </div>
        <label className="flex items-start gap-2 text-xs">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={session.auto_approve}
            onChange={(e) => onPatch({ auto_approve: e.target.checked })}
          />
          <span>
            {t("director.autoApprove")}
            <span className="block text-muted">{t("director.autoApproveHint")}</span>
          </span>
        </label>
        <p className="text-[11px] text-muted">{t("director.estimatesNote")}</p>
      </PopoverContent>
    </Popover>
  );
}
