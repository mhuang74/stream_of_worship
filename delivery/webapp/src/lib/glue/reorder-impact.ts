// What a song reorder costs the Junctions it rewires, computed on the client
// from the resolved Glue state the editor already holds. Client-safe and pure.

export type ReorderImpactOutcome = "stale" | "dissolved";

export interface ReorderImpactEntry {
  /** Item that owns the take (its outgoing Junction). */
  fromItemId: string;
  /** The successor that take was made for. */
  previousToItemId: string;
  /** The successor after the move; null means the item becomes last. */
  proposedToItemId: string | null;
  outcome: ReorderImpactOutcome;
}

export interface ReorderImpactItem {
  id: string;
  glue?: { state: string } | null;
}

/** id → the item immediately after it, or null for the last item. */
function successorMap(items: readonly ReorderImpactItem[]): Map<string, string | null> {
  const successors = new Map<string, string | null>();
  items.forEach((item, index) => {
    successors.set(item.id, items[index + 1]?.id ?? null);
  });
  return successors;
}

/**
 * Approximate because descriptor equality is server-only: this reads the
 * current resolved Junction state the editor already has. Only a ready
 * (in-use) take that stops being in use is reported.
 */
export function describeReorderImpact(
  current: readonly ReorderImpactItem[],
  proposed: readonly ReorderImpactItem[]
): ReorderImpactEntry[] {
  const currentSuccessor = successorMap(current);
  const proposedSuccessor = successorMap(proposed);
  const currentById = new Map(current.map((item) => [item.id, item]));

  const entries: ReorderImpactEntry[] = [];
  for (const item of proposed) {
    const previousToItemId = currentSuccessor.get(item.id);
    const proposedToItemId = proposedSuccessor.get(item.id) ?? null;
    // An item the current order never had (a just-added row) owns no take.
    if (previousToItemId === undefined) continue;
    // An unchanged successor keeps the same descriptor, so the take is intact
    // even when the rows around it moved.
    if (previousToItemId === proposedToItemId) continue;
    if (currentById.get(item.id)?.glue?.state !== "ready") continue;
    // A ready take always has a successor: the last item has no Junction.
    if (previousToItemId === null) continue;
    entries.push({
      fromItemId: item.id,
      previousToItemId,
      proposedToItemId,
      outcome: proposedToItemId === null ? "dissolved" : "stale",
    });
  }
  return entries;
}
