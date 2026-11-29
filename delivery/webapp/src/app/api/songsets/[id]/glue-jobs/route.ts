import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";

import { auth } from "@/lib/auth";
import {
  createGlueJob,
  describeGlueError,
  listGlueJobsForSongset,
} from "@/lib/glue/jobs";

export const dynamic = "force-dynamic";

// Create or replay one durable Generated Transition request (spec:
// specs/async_ai_transition_with_slots_v2.md §4). Descriptors, seeds,
// reservations, and version numbers are always server-side facts; any extra
// field is rejected.
const createGlueJobSchema = z
  .object({
    fromItemId: z.string().min(1),
    target: z.enum(["junction", "intro", "outro"]).optional(),
    beats: z.union([z.literal(2), z.literal(4), z.literal(8), z.literal(16)]),
    mode: z.enum(["fast", "standard"]),
    clientRequestId: z.string().uuid(),
    expectedDescriptorKey: z
      .string()
      .regex(/^[a-f0-9]{64}$/)
      .optional(),
  })
  .strict();

function unauthorized(): NextResponse {
  return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
}

export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) return unauthorized();
    const userId = Number(session.user.id);

    const body: unknown = await request.json().catch(() => null);
    const parsed = createGlueJobSchema.safeParse(body);
    if (!parsed.success) {
      return NextResponse.json(
        {
          code: "GLUE_INVALID_REQUEST",
          message: "Invalid Generated Transition request",
          details: parsed.error.issues,
        },
        { status: 400 }
      );
    }

    const { id } = await params;
    if (
      (parsed.data.target === "intro" || parsed.data.target === "outro") &&
      process.env.SOW_SONGSET_BOUNDARIES_ENABLED !== "1"
    ) {
      return NextResponse.json({ code: "GLUE_NOT_CONFIGURED" }, { status: 409 });
    }

    const result = await createGlueJob({
      songsetId: id,
      userId,
      fromItemId: parsed.data.fromItemId,
      ...(parsed.data.target === undefined ? {} : { target: parsed.data.target }),
      beats: parsed.data.beats,
      mode: parsed.data.mode,
      clientRequestId: parsed.data.clientRequestId,
      ...(parsed.data.expectedDescriptorKey === undefined
        ? {}
        : { expectedDescriptorKey: parsed.data.expectedDescriptorKey }),
    });
    return NextResponse.json(
      { jobId: result.job.id, status: result.job },
      { status: 202 }
    );
  } catch (error) {
    const { status, body } = describeGlueError(error);
    return NextResponse.json(body, { status });
  }
}

/** Legacy discovery endpoint kept readable during the rollout drain. */
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) return unauthorized();
    const { id } = await params;
    const payload = await listGlueJobsForSongset(id, Number(session.user.id));
    return NextResponse.json(payload);
  } catch (error) {
    const { status, body } = describeGlueError(error);
    return NextResponse.json(body, { status });
  }
}
