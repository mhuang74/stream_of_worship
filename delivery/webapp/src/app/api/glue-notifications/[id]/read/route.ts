import { NextRequest, NextResponse } from "next/server";
import { and, eq } from "drizzle-orm";

import { db } from "@/db";
import { glueNotifications } from "@/db/schema";
import { auth } from "@/lib/auth";

export const dynamic = "force-dynamic";

/** Opening a notice deletes it; cross-user ids are indistinguishable from 404. */
export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  const session = await auth.api.getSession({ headers: request.headers });
  if (!session?.user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const { id } = await params;
  const [deleted] = await db
    .delete(glueNotifications)
    .where(
      and(
        eq(glueNotifications.id, id),
        eq(glueNotifications.userId, Number(session.user.id))
      )
    )
    .returning({ id: glueNotifications.id });
  if (!deleted) return NextResponse.json({ error: "Not found" }, { status: 404 });
  return NextResponse.json({ id: deleted.id, read: true });
}
