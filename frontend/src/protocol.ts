import type { AudioTag } from "./audio";

export type RecipeState = {
  recipe_id: string | null;
  step: number;
  paused: boolean;
  recipe: {
    name: string;
    steps: { id: string; title: string; text: string }[];
  } | null;
};
export type Stage =
  | "listening"
  | "hearing"
  | "transcribing"
  | "thinking"
  | "looking up"
  | "speaking";
export type Command = "repeat" | "pause_recipe" | "resume_recipe";
export type Trace = {
  event: string;
  browser_ms?: number;
  server_ms?: number;
  turn?: number;
  utterance?: number;
  generation?: number;
  [key: string]: string | number | boolean | undefined;
};
export type Mode = "local" | "fake";
export type Transcript = AudioTag & {
  role: "user" | "assistant";
  text: string;
  delivery: "spoken" | "pending" | "interrupted";
};
type Base = { v: 1; generation: number };
export type Message =
  | (Base & {
      type: "ready";
      credential: string;
      recovery: "new" | "live" | "saved";
      mode: Mode;
      demo: boolean;
      state: RecipeState;
      remembered: boolean;
      suppressed: number;
      recipes: string[];
    })
  | (Base & { type: "state"; state: RecipeState; remembered: boolean })
  | (Base & { type: "status"; status: Stage })
  | (Base & { type: "trace"; record: Trace })
  | (Base & { type: "resume_failed" | "notice"; message: string })
  | (Base & { type: "turn"; status: Stage; operation: string } & AudioTag)
  | (Base & { type: "stop"; reason: string } & AudioTag)
  | (Base & { type: "audio_end"; chunks: number } & AudioTag)
  | (Base & {
      type: "transcript";
      role: "user" | "assistant";
      text: string;
    } & AudioTag)
  | (Base & {
      type: "retry_result";
      operation: string;
      found: boolean;
      text: string | null;
    })
  | (Base & { type: "committed"; operation: string } & AudioTag)
  | (Base & { type: "mic"; muted: boolean });

export function parseMessage(raw: string): Message | null {
  if (raw.length > 16384) return null;
  try {
    const value = JSON.parse(raw);
    if (!value || value.v !== 1 || typeof value.type !== "string") return null;
    if (
      !["resume_failed", "notice"].includes(value.type) &&
      !Number.isInteger(value.generation)
    )
      return null;
    return value as Message;
  } catch {
    return null;
  }
}
