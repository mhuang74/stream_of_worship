import { describe, expect, it } from "vitest";

import { describeReorderImpact } from "@/lib/glue/reorder-impact";

/** Minimal item: `id` plus the resolved Junction state the editor already has. */
function item(id: string, state?: string) {
  return state === undefined ? { id } : { id, glue: { state } };
}

describe("describeReorderImpact", () => {
  it("reports a ready take that stops matching its successor", () => {
    const current = [item("a", "ready"), item("b"), item("c")];
    // a moves past b: its Junction now pairs a with c.
    const proposed = [item("b"), item("a", "ready"), item("c")];

    expect(describeReorderImpact(current, proposed)).toEqual([
      {
        fromItemId: "a",
        previousToItemId: "b",
        proposedToItemId: "c",
        outcome: "stale",
      },
    ]);
  });

  it("reports a ready take dissolved by the item becoming last", () => {
    const current = [item("a", "ready"), item("b")];
    const proposed = [item("b"), item("a", "ready")];

    expect(describeReorderImpact(current, proposed)).toEqual([
      {
        fromItemId: "a",
        previousToItemId: "b",
        proposedToItemId: null,
        outcome: "dissolved",
      },
    ]);
  });

  it("stays silent when the successor is unchanged or no take is in use", () => {
    // c moves to the front: a still hands over to b, so its take is intact.
    expect(
      describeReorderImpact(
        [item("a", "ready"), item("b"), item("c")],
        [item("c"), item("a", "ready"), item("b")]
      )
    ).toEqual([]);

    for (const state of ["stale", "needs-generation", "disabled", "failed"]) {
      expect(
        describeReorderImpact([item("a", state), item("b"), item("c")], [item("b"), item("a", state), item("c")])
      ).toEqual([]);
    }

    expect(
      describeReorderImpact([item("a"), item("b"), item("c")], [item("b"), item("a"), item("c")])
    ).toEqual([]);
  });

  it("skips an item the current order never had", () => {
    expect(
      describeReorderImpact(
        [item("a"), item("b")],
        [item("new", "ready"), item("b"), item("a")]
      )
    ).toEqual([]);
  });
});
