import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { $api, errorMessage, fetchClient, type Schemas } from "@/api/client";
import { refresh, SHOTS_KEY, STORYBOARD_KEY } from "@/api/events";

export type Storyboard = Schemas["StoryboardOut"];
export type Scene = Schemas["SceneOut"];
export type Shot = Schemas["ShotOut"];
export type BatchEstimate = Schemas["BatchEstimate"];

export function useStoryboard(projectId: string) {
  return $api.useQuery("get", "/api/projects/{project_id}/storyboard", {
    params: { path: { project_id: projectId } },
  });
}

/** One clip or still of the rough cut, in storyboard order. */
export interface CutItem {
  shot: Shot;
  scene: string;
  number: string;
  kind: "clip" | "still";
  url: string;
  /** Seconds a still stays on screen (clips play to their end). */
  seconds: number;
}

const STILL_SECONDS = 3;

/** The rough cut: each shot's newest finished clip, else its approved
 * keyframe as a still for the shot's planned length; shots with neither
 * are left out. */
export function roughCut(board: Storyboard): CutItem[] {
  const items: CutItem[] = [];
  board.scenes.forEach((scene, sceneIndex) => {
    scene.shots.forEach((shot, shotIndex) => {
      const number = `${sceneIndex + 1}.${shotIndex + 1}`;
      const clip = [...shot.clips].reverse().find((c) => c.status === "succeeded" && c.asset);
      if (clip?.asset) {
        items.push({ shot, scene: scene.title, number, kind: "clip", url: clip.asset.url, seconds: 0 });
        return;
      }
      if (shot.keyframe_id) {
        items.push({
          shot,
          scene: scene.title,
          number,
          kind: "still",
          url: `/api/assets/${shot.keyframe_id}/file`,
          seconds: shot.duration ?? STILL_SECONDS,
        });
      }
    });
  });
  return items;
}

/** The newest keyframe picture of a shot, or its approved one. */
export function slotPicture(shot: Shot): string | null {
  if (shot.keyframe_id) return `/api/assets/${shot.keyframe_id}/thumb`;
  const last = [...shot.keyframes].reverse().find((k) => k.asset?.thumb_url);
  return last?.asset?.thumb_url ?? null;
}

export function useStoryboardActions(projectId: string) {
  const queryClient = useQueryClient();
  const project = { params: { path: { project_id: projectId } } };
  const done = () => {
    void refresh(queryClient, { queryKey: STORYBOARD_KEY });
    void refresh(queryClient, { queryKey: SHOTS_KEY });
  };
  const check = <T>(result: { data?: T; error?: unknown }): T | null => {
    if (result.error) {
      toast.error(errorMessage(result.error));
      return null;
    }
    done();
    return result.data ?? null;
  };
  return {
    estimateKeyframes: async (count: number, shotIds: string[] = []) =>
      (
        await fetchClient.POST("/api/projects/{project_id}/storyboard/keyframes/estimate", {
          ...project,
          body: { count, shot_ids: shotIds },
        })
      ).data ?? null,
    makeKeyframes: async (count: number, shotIds: string[] = []) =>
      check(
        await fetchClient.POST("/api/projects/{project_id}/storyboard/keyframes", {
          ...project,
          body: { count, shot_ids: shotIds },
        }),
      ),
    estimateAnimation: async (shotIds: string[] = []) =>
      (
        await fetchClient.POST("/api/projects/{project_id}/storyboard/animate/estimate", {
          ...project,
          body: { shot_ids: shotIds },
        })
      ).data ?? null,
    animate: async (shotIds: string[] = []) =>
      check(
        await fetchClient.POST("/api/projects/{project_id}/storyboard/animate", {
          ...project,
          body: { shot_ids: shotIds },
        }),
      ),
    approve: async (shotId: string, assetId: string | null) =>
      check(
        await fetchClient.POST("/api/shots/{shot_id}/approve", {
          params: { path: { shot_id: shotId } },
          body: { asset_id: assetId },
        }),
      ),
    reject: async (shotId: string, assetId: string) =>
      check(
        await fetchClient.POST("/api/shots/{shot_id}/reject", {
          params: { path: { shot_id: shotId } },
          body: { asset_id: assetId },
        }),
      ),
    patch: async (shotId: string, body: Schemas["ShotPatch"]) =>
      check(await fetchClient.PATCH("/api/shots/{shot_id}", { params: { path: { shot_id: shotId } }, body })),
    reorder: async (body: Schemas["StoryboardOrder"]) =>
      check(await fetchClient.POST("/api/projects/{project_id}/storyboard/order", { ...project, body })),
  };
}

export type StoryboardActions = ReturnType<typeof useStoryboardActions>;
