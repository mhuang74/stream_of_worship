import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";

import { auth } from "@/lib/auth";
import { describeGlueError, retryGlueJob } from "@/lib/glue/jobs";

export const dynamic = "force-dynamic";

const retrySchema = z.object({ clientRequestId: z.string().uuid() }).strict();

/**
 * Fresh paid generation from terminal failed/cancelled history (spec §5).
 * Admission, reservation, insertion, and dismissal of the old row are one
 * transaction; dispatch-failed uses the same-job redispatch route instead.
 */
export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }
    const body: unknown = await request.json().catch(() => null);
    const parsed = retrySchema.safeParse(body);
    if (!parsed.success) {
      return NextResponse.json(
        { code: "GLUE_INVALID_REQUEST", message: "Invalid retry request" },
        { status: 400 }
      );
    }
    const { id } = await params;
    const result = await retryGlueJob({
      jobId: id,
      userId: Number(session.user.id),
      clientRequestId: parsed.data.clientRequestId,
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
