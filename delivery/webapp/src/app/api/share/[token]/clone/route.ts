import { NextResponse, type NextRequest } from "next/server";

import { auth } from "@/lib/auth";
import { copySongsetFromShare } from "@/lib/db/shared-songset-clone";
import { enforceRateLimit } from "@/lib/rate-limit";
import { findActiveShare } from "@/lib/share-access";

/**
 * Copy a Shared Songset into the recipient's account. The token is the only
 * source identity: the client never supplies a Songset id, so an authenticated
 * user cannot copy a Songset it was never given a link to.
 */
export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ token: string }> },
): Promise<NextResponse> {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }
    const userId = Number(session.user.id);

    const allowed = await enforceRateLimit(`clone-user:${userId}`, "sow:share-clone", 5);
    if (!allowed) {
      return NextResponse.json({ error: "Rate limit exceeded" }, { status: 429 });
    }

    const { token } = await params;
    const access = await findActiveShare(token);

    if (access.kind === "not-found") {
      return NextResponse.json({ error: "Share not found" }, { status: 404 });
    }
    if (access.kind === "revoked") {
      return NextResponse.json(
        { error: "This share link has been revoked" },
        { status: 410 },
      );
    }
    if (access.kind === "expired") {
      return NextResponse.json(
        { error: "This share link has expired" },
        { status: 410 },
      );
    }

    const result = await copySongsetFromShare(access.share.songsetId, userId);
    if (!result) {
      return NextResponse.json({ error: "Shared songset not found" }, { status: 404 });
    }

    return NextResponse.json(result, { status: 201 });
  } catch (error) {
    console.error("Error copying shared songset:", error);
    return NextResponse.json(
      { error: "Failed to copy shared songset" },
      { status: 500 },
    );
  }
}
