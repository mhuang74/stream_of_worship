import { NextRequest, NextResponse } from "next/server";

import { auth } from "@/lib/auth";
import { loadResolvedGlueTargets } from "@/lib/glue/resolve";

export const dynamic = "force-dynamic";

/**
 * One owner-scoped read for every Junction plus Intro and Outro, with a single
 * quota snapshot (spec: specs/async_ai_transition_with_slots_v2.md §4).
 */
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  const session = await auth.api.getSession({ headers: request.headers });
  if (!session?.user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const { id } = await params;
  try {
    const { targets, quota, standardInFlight } = await loadResolvedGlueTargets(
      id,
      Number(session.user.id)
    );
    const response = NextResponse.json({
      songsetId: id,
      targets,
      quota,
      standardInFlight,
    });
    response.headers.set("Cache-Control", "no-store");
    return response;
  } catch (error) {
    console.error("Error loading Generated Transition versions:", error);
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
}
