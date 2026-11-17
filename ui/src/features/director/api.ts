import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { $api, errorMessage, fetchClient, type Schemas } from "@/api/client";
import { refresh } from "@/api/events";

export const SESSIONS_KEY = ["get", "/api/director/sessions"] as const;
export const SESSION_KEY = ["get", "/api/director/sessions/{session_id}"] as const;

export function useSessions(projectId: string, archived = false) {
  return $api.useQuery("get", "/api/director/sessions", {
    params: { query: { project_id: projectId, archived } },
  });
}

export function useSession(sessionId: string | null) {
  return $api.useQuery(
    "get",
    "/api/director/sessions/{session_id}",
    { params: { path: { session_id: sessionId ?? "" } } },
    { enabled: Boolean(sessionId) },
  );
}

type Detail = Schemas["DirectorSessionDetail"];
type Result = { data?: Detail; error?: unknown };

/** The panel's actions; each refreshes the session and the list. */
export function useDirectorActions() {
  const queryClient = useQueryClient();
  const settle = async (result: Result): Promise<Detail | null> => {
    if (result.error) {
      toast.error(errorMessage(result.error));
      return null;
    }
    if (result.data) {
      queryClient.setQueryData([...SESSION_KEY, { params: { path: { session_id: result.data.id } } }], result.data);
    }
    void refresh(queryClient, { queryKey: SESSIONS_KEY });
    return result.data ?? null;
  };
  const path = (sessionId: string) => ({ params: { path: { session_id: sessionId } } });
  return {
    create: async (projectId: string) =>
      settle(await fetchClient.POST("/api/director/sessions", { body: { project_id: projectId } })),
    send: async (sessionId: string, text: string, assetIds: string[] = []) =>
      settle(
        await fetchClient.POST("/api/director/sessions/{session_id}/messages", {
          ...path(sessionId),
          body: { text, asset_ids: assetIds },
        }),
      ),
    cancel: async (sessionId: string) =>
      settle(await fetchClient.POST("/api/director/sessions/{session_id}/cancel", path(sessionId))),
    retry: async (sessionId: string) =>
      settle(await fetchClient.POST("/api/director/sessions/{session_id}/retry", path(sessionId))),
    patch: async (sessionId: string, body: Schemas["DirectorSessionPatch"]) =>
      settle(await fetchClient.PATCH("/api/director/sessions/{session_id}", { ...path(sessionId), body })),
    approve: async (sessionId: string, callId: string, approve: boolean) =>
      settle(
        await fetchClient.POST("/api/director/sessions/{session_id}/calls/{call_id}/approve", {
          params: { path: { session_id: sessionId, call_id: callId } },
          body: { approve },
        }),
      ),
    answer: async (sessionId: string, callId: string, body: Schemas["DirectorAnswers"]) =>
      settle(
        await fetchClient.POST("/api/director/sessions/{session_id}/calls/{call_id}/answer", {
          params: { path: { session_id: sessionId, call_id: callId } },
          body,
        }),
      ),
  };
}

export type DirectorActions = ReturnType<typeof useDirectorActions>;
