import { create } from "zustand";
import { persist } from "zustand/middleware";

/** The Director panel's own state (M6.3): which session is open in each
 * project and whether the panel fills the screen (kept), and the reply being
 * written right now (not kept). */
interface DirectorState {
  active: Record<string, string>;
  expanded: boolean;
  /** Text streamed so far per session, until the stored reply arrives. */
  streaming: Record<string, string>;
  setActive: (projectId: string, sessionId: string | null) => void;
  setExpanded: (expanded: boolean) => void;
  append: (sessionId: string, text: string) => void;
  clear: (sessionId: string) => void;
}

export const useDirectorStore = create<DirectorState>()(
  persist(
    (set) => ({
      active: {},
      expanded: false,
      streaming: {},
      setActive: (projectId, sessionId) =>
        set((s) => {
          const active = { ...s.active };
          if (sessionId) active[projectId] = sessionId;
          else delete active[projectId];
          return { active };
        }),
      setExpanded: (expanded) => set({ expanded }),
      append: (sessionId, text) =>
        set((s) => ({ streaming: { ...s.streaming, [sessionId]: (s.streaming[sessionId] ?? "") + text } })),
      clear: (sessionId) =>
        set((s) => {
          if (!(sessionId in s.streaming)) return s;
          const streaming = { ...s.streaming };
          delete streaming[sessionId];
          return { streaming };
        }),
    }),
    {
      name: "framestudio-director",
      partialize: (s) => ({ active: s.active, expanded: s.expanded }),
    },
  ),
);
