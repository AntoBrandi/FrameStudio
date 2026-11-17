import type { Schemas } from "@/api/client";

export type SessionDetail = Schemas["DirectorSessionDetail"];
export type SessionOut = Schemas["DirectorSessionOut"];
export type MessageOut = Schemas["DirectorMessageOut"];
export type ToolCallOut = Schemas["DirectorCallOut"];
export type SpendEstimate = Schemas["SpendEstimate"];

/** A reply's text as blocks: plain paragraphs, and runs of numbered lines,
 * which are prompts the Director proposes (shown as cards to copy, edit or run). */
export type Block = { kind: "text"; text: string } | { kind: "prompts"; items: { n: number; text: string }[] };

const NUMBERED = /^\s*(\d{1,2})[.)]\s+(.+)$/;

export function blocksOf(text: string): Block[] {
  const blocks: Block[] = [];
  let paragraph: string[] = [];
  const flush = () => {
    const joined = paragraph.join("\n").trim();
    if (joined) blocks.push({ kind: "text", text: joined });
    paragraph = [];
  };
  for (const line of text.split("\n")) {
    const match = NUMBERED.exec(line);
    if (match) {
      flush();
      const item = { n: Number(match[1]), text: (match[2] ?? "").trim() };
      const last = blocks[blocks.length - 1];
      if (last?.kind === "prompts") last.items.push(item);
      else blocks.push({ kind: "prompts", items: [item] });
    } else if (!line.trim()) {
      flush();
    } else {
      paragraph.push(line);
    }
  }
  flush();
  return blocks;
}

/** Calls still in progress for the loop (not waiting for the user). */
export const BUSY = new Set(["pending", "approved", "running"]);
export const FAILED = new Set(["error", "denied", "cancelled"]);

/** The generations a generate call started, once known. */
export function generationIds(call: ToolCallOut): string[] {
  const made = call.result?.generations;
  if (!Array.isArray(made)) return [];
  return made
    .map((g: unknown) => (g && typeof g === "object" && "id" in g ? String((g as { id: unknown }).id) : ""))
    .filter(Boolean);
}

/** Calls that start generations (their results show with live progress). */
const MAKERS = new Set(["generate_image", "generate_video", "make_keyframes", "animate_shots"]);

export function isGenerate(call: ToolCallOut): boolean {
  return MAKERS.has(call.name);
}

export function formatSeconds(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = seconds / 60;
  return minutes < 60 ? `${minutes.toFixed(minutes < 10 ? 1 : 0)} min` : `${(minutes / 60).toFixed(1)} h`;
}

export function formatUsd(value: number): string {
  return `$${value.toFixed(value !== 0 && Math.abs(value) < 0.1 ? 3 : 2)}`;
}

/** "$0.020", "~2 s GPU", or both. */
export function formatEstimate(estimate: SpendEstimate | null | undefined): string {
  if (!estimate) return "";
  const parts: string[] = [];
  if (estimate.cost_usd != null) parts.push(formatUsd(estimate.cost_usd));
  if (estimate.gpu_seconds != null) parts.push(`~${formatSeconds(estimate.gpu_seconds)} GPU`);
  return parts.join(" · ");
}

export function formatTokens(count: number): string {
  if (count < 1000) return String(count);
  return count < 1_000_000 ? `${(count / 1000).toFixed(1)}k` : `${(count / 1e6).toFixed(2)}M`;
}

/** The text of a message (its text parts, in order). */
export function textOf(message: MessageOut): string {
  return message.parts
    .filter((p) => p.type === "text")
    .map((p) => p.text ?? "")
    .join("\n\n");
}

export function reasoningOf(message: MessageOut): string {
  return message.parts
    .filter((p) => p.type === "reasoning")
    .map((p) => p.text ?? "")
    .join("\n\n");
}
