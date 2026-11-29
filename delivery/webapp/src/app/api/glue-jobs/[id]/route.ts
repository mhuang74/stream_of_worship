import { NextRequest, NextResponse } from "next/server";

import { auth } from "@/lib/auth";
import { deleteGlueVersion, describeGlueError, getGlueJobStatus } from "@/lib/glue/jobs";

export const dynamic = "force-dynamic";

/** One job's durable status (no percentage field). */
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const { id } = await params;
    const status = await getGlueJobStatus(id, Number(session.user.id));
    return NextResponse.json(status);
  } catch (error) {
    const { status, body } = describeGlueError(error);
    return NextResponse.json(body, { status });
  }
}

/**
 * Permanent removal of one version, or dismissal of terminal history. Ready
 * audio is deleted from R2 before its rows are tombstoned; an in-use version is
 * refused until the user turns it off (spec §5).
 */
export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }
    const { id } = await params;
    const result = await deleteGlueVersion({
      jobId: id,
      userId: Number(session.user.id),
    });
    return NextResponse.json(result);
  } catch (error) {
    const { status, body } = describeGlueError(error);
    return NextResponse.json(body, { status });
  }
}
