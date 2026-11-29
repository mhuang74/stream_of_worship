import { NextRequest, NextResponse } from "next/server";
import { auth } from "@/lib/auth";
import {
  addSongsetItem,
  updateSongsetItem,
  GlueSelectionError,
  SongsetRenderValidationError,
} from "@/lib/db/songsets";
import { deleteSongsetItemWithGlue } from "@/lib/glue/cleanup";
import { GlueJobRequestError } from "@/lib/glue/errors";
import { z } from "zod";

const createSongsetItemSchema = z.object({
  songId: z.string().min(1),
  recordingHashPrefix: z.string().optional(),
  gapBeats: z.number().optional(),
  crossfadeEnabled: z.number().int().min(0).max(1).optional(),
  crossfadeDurationSeconds: z.number().optional(),
  keyShiftSemitones: z.number().int().min(-12).max(12).optional(),
  tempoRatio: z.number().positive().optional(),
});

const updateSongsetItemSchema = z
  .object({
  itemId: z.string().min(1),
  songId: z.string().min(1).optional(),
  recordingHashPrefix: z.string().optional(),
  gapBeats: z.number().optional(),
  crossfadeEnabled: z.number().int().min(0).max(1).optional(),
  crossfadeDurationSeconds: z.number().optional(),
  keyShiftSemitones: z.number().int().min(-12).max(12).optional(),
  tempoRatio: z.number().positive().optional(),
  glueActiveTakeId: z.string().uuid().nullable().optional(),
})
  .strict();

export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const body = await request.json();
    const parsed = createSongsetItemSchema.safeParse(body);

    if (!parsed.success) {
      return NextResponse.json(
        { error: "Invalid input", details: parsed.error.issues },
        { status: 400 }
      );
    }

    const { id } = await params;
    const item = await addSongsetItem(id, Number(session.user.id), parsed.data);

    if (!item) {
      return NextResponse.json({ error: "Songset not found" }, { status: 404 });
    }

    return NextResponse.json(item, { status: 201 });
  } catch (error) {
    if (error instanceof SongsetRenderValidationError) {
      return NextResponse.json(
        { error: error.message, code: error.code },
        { status: 409 }
      );
    }

    console.error("Error adding songset item:", error);
    return NextResponse.json(
      { error: "Failed to add songset item" },
      { status: 500 }
    );
  }
}

export async function PATCH(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const body = await request.json();
    const parsed = updateSongsetItemSchema.safeParse(body);

    if (!parsed.success) {
      return NextResponse.json(
        { error: "Invalid input", details: parsed.error.issues },
        { status: 400 }
      );
    }

    const { id } = await params;
    const item = await updateSongsetItem(
      parsed.data.itemId,
      id,
      Number(session.user.id),
      parsed.data
    );

    if (!item) {
      return NextResponse.json(
        { error: "Songset item not found" },
        { status: 404 }
      );
    }

    return NextResponse.json(item);
  } catch (error) {
    if (error instanceof GlueSelectionError) {
      return NextResponse.json(
        { code: error.code, message: error.message },
        { status: error.status }
      );
    }
    console.error("Error updating songset item:", error);
    return NextResponse.json(
      { error: "Failed to update songset item" },
      { status: 500 }
    );
  }
}

export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const searchParams = request.nextUrl.searchParams;
    const itemId = searchParams.get("itemId");

    if (!itemId) {
      return NextResponse.json(
        { error: "itemId is required" },
        { status: 400 }
      );
    }

    const { id } = await params;
    const deleted = await deleteSongsetItemWithGlue(
      itemId,
      id,
      Number(session.user.id)
    );

    if (!deleted) {
      return NextResponse.json(
        { error: "Songset item not found" },
        { status: 404 }
      );
    }

    return NextResponse.json({ success: true });
  } catch (error) {
    if (error instanceof GlueJobRequestError) {
      return NextResponse.json(
        { code: error.code, message: error.message },
        { status: error.status }
      );
    }
    console.error("Error deleting songset item:", error);
    return NextResponse.json(
      { error: "Failed to delete songset item" },
      { status: 500 }
    );
  }
}
