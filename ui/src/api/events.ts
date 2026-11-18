import type { InvalidateQueryFilters, QueryClient, QueryKey } from "@tanstack/react-query";
import { useDirectorStore } from "@/features/director/store";
import { applyEngine, ENGINES_KEY, type EngineOut, type EngineState } from "@/features/engines/LocalEngine";
import { applyInstall, LOCAL_MODELS_KEY, type LibraryModel } from "@/features/local-models/ModelLibrary";
import type { AppSettings, GenerationOut, JobOut, Schemas } from "./client";

type InstallOut = Schemas["InstallOut"];

/** Wire format of one Server-Sent Event's ``data`` field. */
export interface EventEnvelope<T> {
  type: string;
  data: T;
  at: string;
}

export interface JobProgress {
  id: string;
  progress: number;
  message: string | null;
}

export const JOBS_KEY = ["get", "/api/jobs"] as const;
export const GENERATIONS_KEY = ["get", "/api/generations"] as const;
export const ASSETS_KEY = ["get", "/api/assets"] as const;
export const SETTINGS_KEY = ["get", "/api/settings"] as const;
export const SHOTS_KEY = ["get", "/api/shots"] as const;
export const STORYBOARD_KEY = ["get", "/api/projects/{project_id}/storyboard"] as const;

const ACTIVE = new Set(["queued", "submitting", "running"]);

export function isActive(state: string): boolean {
  return ACTIVE.has(state);
}

export function upsertById<T extends { id: string }>(list: T[] | undefined, item: T, insert = true): T[] | undefined {
  if (!list) return list;
  const index = list.findIndex((entry) => entry.id === item.id);
  if (index === -1) return insert ? [item, ...list] : list;
  const next = list.slice();
  next[index] = item;
  return next;
}

export function applyProgress(list: JobOut[] | undefined, update: JobProgress): JobOut[] | undefined {
  if (!list) return list;
  return list.map((job) =>
    job.id === update.id && job.state === "running"
      ? { ...job, progress: update.progress, message: update.message }
      : job,
  );
}

interface GenerationFilters {
  mode?: string;
  project_id?: string;
  hide_failed?: boolean;
}

/** The filters a generations query was made with. */
function queryFilters(queryKey: QueryKey): GenerationFilters {
  const init = queryKey[2] as { params?: { query?: GenerationFilters } } | undefined;
  return init?.params?.query ?? {};
}

/** Whether a generations query (by its key) lists this generation: its mode
 * and project ("none" for the global library) must match. */
export function listsGeneration(queryKey: QueryKey, generation: Pick<GenerationOut, "mode" | "project_id">): boolean {
  const filters = queryFilters(queryKey);
  if (filters.mode !== undefined && filters.mode !== generation.mode) return false;
  if (filters.project_id === undefined) return true;
  return filters.project_id === "none" ? generation.project_id == null : filters.project_id === generation.project_id;
}

/** Put new generations into every cached list that shows them. */
export function insertGenerations(queryClient: QueryClient, generations: GenerationOut[]): void {
  for (const generation of [...generations].reverse()) {
    for (const query of queryClient.getQueryCache().findAll({ queryKey: GENERATIONS_KEY })) {
      if (!listsGeneration(query.queryKey, generation)) continue;
      // An event may have arrived before the POST answered (a job that fails
      // at once): what is cached is newer than this response, so keep it.
      queryClient.setQueryData<GenerationOut[]>(query.queryKey, (list) =>
        list?.some((entry) => entry.id === generation.id) ? list : upsertById(list, generation),
      );
    }
  }
}

/**
 * Refetch queries so the result reflects every change made so far. A plain
 * invalidation joins a first fetch that is still in flight (and may have read
 * the database before the change); cancelling first makes it start over.
 */
export async function refresh(queryClient: QueryClient, filters?: InvalidateQueryFilters): Promise<void> {
  await queryClient.cancelQueries(filters);
  await queryClient.invalidateQueries(filters);
}

const LIBRARY_PATHS = [
  "/api/assets",
  "/api/folders",
  "/api/projects",
  "/api/generations",
  "/api/storage",
  "/api/elements",
  // A finished clip's continuity is scored when its shot is next read.
  "/api/shots",
];

/** Everything the library shows: lists, counts, summaries, feeds. */
export const libraryFilter: InvalidateQueryFilters = {
  predicate: (query) => {
    const path = query.queryKey[1];
    return typeof path === "string" && LIBRARY_PATHS.some((prefix) => path.startsWith(prefix));
  },
};

export interface EventHandlers {
  onJobFinished?: (job: JobOut) => void;
  onAuthLost?: () => void;
}

/** Feed the event stream into the query cache. Returns a disconnect function. */
export function connectEvents(queryClient: QueryClient, handlers: EventHandlers = {}): () => void {
  const source = new EventSource("/api/events");
  const parse = <T>(event: MessageEvent<string>): T => (JSON.parse(event.data) as EventEnvelope<T>).data;

  source.addEventListener("job.updated", (event) => {
    const job = parse<JobOut>(event as MessageEvent<string>);
    const lists = queryClient.getQueriesData<JobOut[]>({ queryKey: JOBS_KEY });
    const previous = lists.flatMap(([, list]) => list ?? []).find((entry) => entry.id === job.id);
    queryClient.setQueriesData<JobOut[]>({ queryKey: JOBS_KEY }, (list) => upsertById(list, job));
    if (previous && isActive(previous.state) && !isActive(job.state)) handlers.onJobFinished?.(job);
  });

  source.addEventListener("job.progress", (event) => {
    const update = parse<JobProgress>(event as MessageEvent<string>);
    queryClient.setQueriesData<JobOut[]>({ queryKey: JOBS_KEY }, (list) => applyProgress(list, update));
  });

  source.addEventListener("generation.updated", (event) => {
    const generation = parse<GenerationOut>(event as MessageEvent<string>);
    const failed = ["failed", "cancelled", "interrupted"].includes(generation.status);
    for (const query of queryClient.getQueryCache().findAll({ queryKey: GENERATIONS_KEY })) {
      // A fetch in flight (say, started by the asset event a moment earlier)
      // may have read the database before this change and would overwrite it.
      const inFlight = query.state.fetchStatus === "fetching";
      const filters = queryFilters(query.queryKey);
      if (filters.hide_failed && failed) {
        queryClient.setQueryData<GenerationOut[]>(query.queryKey, (list) =>
          list?.filter((entry) => entry.id !== generation.id),
        );
      } else {
        const matches = listsGeneration(query.queryKey, generation);
        queryClient.setQueryData<GenerationOut[]>(query.queryKey, (list) => upsertById(list, generation, matches));
      }
      // Data set during a fetch is what a cancel restores, so this keeps the
      // update on screen while the fetch starts over.
      if (inFlight) void refresh(queryClient, { queryKey: query.queryKey, exact: true });
    }
    // A planned shot (M5.7) shows its keyframes and clips as they progress.
    if (generation.shot_id) {
      void refresh(queryClient, { queryKey: SHOTS_KEY });
      void refresh(queryClient, { queryKey: STORYBOARD_KEY });
    }
  });

  // Planned shots and the storyboard (M5.7, M6.5).
  const refreshShots = () => {
    void refresh(queryClient, { queryKey: SHOTS_KEY });
    void refresh(queryClient, { queryKey: STORYBOARD_KEY });
  };
  source.addEventListener("shot.updated", refreshShots);
  source.addEventListener("storyboard.updated", refreshShots);

  // The Director (M6.2): sessions change as it works; its reply streams in.
  source.addEventListener("director.updated", () => {
    void refresh(queryClient, { queryKey: ["get", "/api/director/sessions/{session_id}"] });
    void refresh(queryClient, { queryKey: ["get", "/api/director/sessions"] });
  });
  source.addEventListener("director.delta", (event) => {
    const delta = parse<{ id: string; text: string }>(event as MessageEvent<string>);
    useDirectorStore.getState().append(delta.id, delta.text);
  });

  // Language models on this computer (M6.7) follow llama.cpp and model installs.
  const refreshLocalModels = () => {
    void refresh(queryClient, { queryKey: ["get", "/api/llm/local"] });
    void refresh(queryClient, { queryKey: ["get", "/api/llm"] });
  };

  // Local engines (M3.3): install, start, stop and loaded model, as they change.
  source.addEventListener("engine.updated", (event) => {
    const state = parse<EngineState>(event as MessageEvent<string>);
    const inFlight = queryClient.getQueryState(ENGINES_KEY)?.fetchStatus === "fetching";
    queryClient.setQueryData<EngineOut[]>(ENGINES_KEY, (list) => applyEngine(list, state));
    if (inFlight) void refresh(queryClient, { queryKey: ENGINES_KEY, exact: true });
    if (state.id === "llamacpp") refreshLocalModels();
  });

  // Model downloads (M3.4): progress lands in the library list as it arrives.
  source.addEventListener("model_install.updated", (event) => {
    const install = parse<InstallOut>(event as MessageEvent<string>);
    for (const query of queryClient.getQueryCache().findAll({ queryKey: LOCAL_MODELS_KEY })) {
      // A fetch in flight may have read the list before this change: restart it.
      const inFlight = query.state.fetchStatus === "fetching";
      queryClient.setQueryData<LibraryModel[]>(query.queryKey, (list) => applyInstall(list, install));
      if (inFlight) void refresh(queryClient, { queryKey: query.queryKey, exact: true });
    }
    if (install.status === "installed") refreshLocalModels();
  });
  source.addEventListener("model_install.removed", () => {
    void refresh(queryClient, { queryKey: LOCAL_MODELS_KEY });
    refreshLocalModels();
  });

  // Library changes (here or in another window) refresh lists, counts and summaries.
  const refreshLibrary = () => void refresh(queryClient, libraryFilter);
  source.addEventListener("asset.created", refreshLibrary);
  source.addEventListener("library.changed", refreshLibrary);

  // Connections and spending (another window, or a job that just paid).
  const refreshConnections = () => {
    void refresh(queryClient, { queryKey: ["get", "/api/connections"] });
    void refresh(queryClient, { queryKey: ["get", "/api/usage"] });
    void refresh(queryClient, { queryKey: ["get", "/api/llm"] });
    void refresh(queryClient, { queryKey: ["get", "/api/llm/local"] });
  };
  source.addEventListener("connections.changed", refreshConnections);
  source.addEventListener("catalog.changed", () => void refresh(queryClient, { queryKey: ["get", "/api/models"] }));
  source.addEventListener("usage.recorded", refreshConnections);

  source.addEventListener("settings.updated", (event) => {
    queryClient.setQueryData<AppSettings>(SETTINGS_KEY, parse<AppSettings>(event as MessageEvent<string>));
    void refresh(queryClient, { queryKey: ["get", "/api/llm"] }); // model choices live in settings
    void refresh(queryClient, { queryKey: ["get", "/api/hardware"] }); // the tier setting
    void refresh(queryClient, { queryKey: ["get", "/api/llm/local"] }); // where the local model runs
    void refresh(queryClient, { queryKey: ["get", "/api/engines"] }); // llama.cpp's plan follows it
    void refresh(queryClient, { queryKey: ["get", "/api/setup/recommendations"] });
  });

  source.addEventListener("resync", () => {
    void queryClient.invalidateQueries();
  });

  // Whatever happened before the stream (re)connected was not delivered:
  // refetch what is on screen once the subscription exists. Fetches still in
  // flight may have read the database before those changes (an invalidation
  // would only join them), so cancel them first and start over.
  source.onopen = () => void refresh(queryClient);

  let checking = false;
  source.onerror = () => {
    // EventSource reconnects on its own; only find out whether we were signed out.
    if (checking) return;
    checking = true;
    fetch("/api/system/info", { credentials: "same-origin" })
      .then((response) => {
        if (response.status === 401) {
          source.close();
          handlers.onAuthLost?.();
        }
      })
      .catch(() => undefined)
      .finally(() => {
        checking = false;
      });
  };

  return () => source.close();
}
