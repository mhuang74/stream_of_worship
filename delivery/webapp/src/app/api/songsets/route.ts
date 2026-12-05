import { NextRequest, NextResponse } from "next/server";
import { auth } from "@/lib/auth";
import { listSongsetSummaries, createSongset } from "@/lib/db/songsets";
import { SONGSET_MAX_SONGS } from "@/lib/constants";
import { z } from "zod";

const createSongsetSchema = z.object({
  name: z.string().min(1).max(255),
  description: z.string().max(1000).optional(),
  songIds: z.array(z.string().min(1)).max(SONGSET_MAX_SONGS).optional(),
});

export async function GET(request: NextRequest) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const searchParams = request.nextUrl.searchParams;
    const rawLimit = parseInt(searchParams.get("limit") ?? "50");
    const limit = Math.min(isNaN(rawLimit) ? 50 : rawLimit, 100);
    const rawOffset = parseInt(searchParams.get("offset") ?? "0");
    const offset = isNaN(rawOffset) ? 0 : rawOffset;
    const search = searchParams.get("search")?.trim() || undefined;

    const userId = Number(session.user.id);
    const result = searchParams.get("worship") === "true"
      ? await listSongsetSummaries(userId, limit, offset, search, true)
      : await listSongsetSummaries(userId, limit, offset, search);

    return NextResponse.json(result);
  } catch (error) {
    console.error("Error listing songsets:", error);
    return NextResponse.json(
      { error: "Failed to list songsets" },
      { status: 500 }
    );
  }
}

export async function POST(request: NextRequest) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const body = await request.json();
    const parsed = createSongsetSchema.safeParse(body);

    if (!parsed.success) {
      return NextResponse.json(
        { error: "Invalid input", details: parsed.error.issues },
        { status: 400 }
      );
    }

    const songset = await createSongset(Number(session.user.id), parsed.data);

    if ("error" in songset) {
      return NextResponse.json(
        { error: songset.error },
        { status: songset.status }
      );
    }

    return NextResponse.json(songset, { status: 201 });
  } catch (error) {
    console.error("Error creating songset:", error);
    return NextResponse.json(
      { error: "Failed to create songset" },
      { status: 500 }
    );
  }
}
