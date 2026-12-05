/** Raw/staged/canonical keys a Glue job can own. Idempotent to delete. */
export interface GlueJobObjectKeySource {
  id: string;
  userId: number;
  descriptorKey: string;
  pendingTakeId: string | null;
  resultingTakeId: string | null;
  rawResponseR2Key: string | null;
  providerContextJson: unknown;
}

export interface GlueTakeObjectKeySource {
  r2Key: string | null;
  rawResponseR2Key: string | null;
}

/**
 * Canonical stored-audio key for a ready take. The Glue worker writes staged
 * audio here; a Songset copy writes the same shape under the recipient's id.
 */
export function glueTakeR2Key(userId: number, descriptorKey: string, takeId: string): string {
  return `glues/${userId}/${descriptorKey}/take-${takeId}.wav`;
}

export function glueJobObjectKeys(
  job: GlueJobObjectKeySource,
  take?: GlueTakeObjectKeySource
): string[] {
  const keys = new Set<string>();
  if (take?.r2Key) keys.add(take.r2Key);
  if (take?.rawResponseR2Key) keys.add(take.rawResponseR2Key);
  if (job.rawResponseR2Key) keys.add(job.rawResponseR2Key);
  keys.add(`glues/${job.userId}/jobs/${job.id}/response.pcm`);
  keys.add(`glue-simdps-tmp/raw/${job.userId}/jobs/${job.id}/response.pcm`);
  const takeId = job.pendingTakeId ?? job.resultingTakeId;
  if (takeId) {
    keys.add(`glue-simdps-tmp/staged/${job.userId}/jobs/${job.id}/${takeId}.wav`);
    keys.add(`glues/${job.userId}/${job.descriptorKey}/take-${takeId}.wav`);
  }
  const context = job.providerContextJson;
  if (typeof context === "object" && context !== null) {
    const route = context as { winner?: unknown; attempts?: unknown };
    const attempts = route.attempts && typeof route.attempts === "object"
      ? Object.values(route.attempts)
      : [];
    for (const source of [context, route.winner, ...attempts]) {
      if (source && typeof source === "object" && "result_key" in source) {
        if (typeof source.result_key === "string") keys.add(source.result_key);
      }
    }
  }
  return [...keys];
}
