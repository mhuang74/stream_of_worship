import { NextRequest, NextResponse } from "next/server";
import { auth } from "@/lib/auth";
import { getSongsetEditorData, updateSongset, updateSongsetEdgeCrossfade } from "@/lib/db/songsets";
import { deleteSongsetWithGlue } from "@/lib/glue/cleanup";
import { GlueJobRequestError } from "@/lib/glue/errors";
import { z } from "zod";

const milliseconds = z.union([z.literal(30), z.literal(120)]);
const edgeCrossfade = z.discriminatedUnion("target", [
  z.object({ target: z.literal("intro"), side: z.literal("exit"), milliseconds }).strict(),
  z.object({ target: z.literal("outro"), side: z.literal("entrance"), milliseconds }).strict(),
  z.object({
    target: z.literal("junction"),
    itemId: z.string().min(1).max(255),
    side: z.enum(["entrance", "exit"]),
    milliseconds,
  }).strict(),
]);

const updateSongsetSchema = z.object({
  name: z.string().min(1).max(255).optional(),
  description: z.string().max(1000).optional(),
  edgeCrossfade: edgeCrossfade.optional(),
  boundary: z
    .object({
      target: z.enum(["intro", "outro"]),
      takeId: z.string().uuid().nullable(),
    })
    .strict()
    .optional(),
}).refine(({ edgeCrossfade, boundary, name, description }) =>
  !edgeCrossfade || (boundary === undefined && name === undefined && description === undefined),
  "Send an Edge Crossfade edit on its own",
);

export async function GET(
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

    const { id } = await params;
    const songset = await getSongsetEditorData(id, Number(session.user.id));

    if (!songset) {
      return NextResponse.json({ error: "Songset not found" }, { status: 404 });
    }

    // This body carries per-saved-state Glue facts (selected take, junction
    // state, duration). A service worker or the browser HTTP cache answering a
    // later request with the previous write's body showed a take that had just
    // been cleared, so no cache layer may store it.
    return NextResponse.json(songset, {
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    console.error("Error getting songset:", error);
    return NextResponse.json(
      { error: "Failed to get songset" },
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
    const parsed = updateSongsetSchema.safeParse(body);

    if (!parsed.success) {
      return NextResponse.json(
        { error: "Invalid input", details: parsed.error.issues },
        { status: 400 }
      );
    }

    const { id } = await params;
    if (parsed.data.edgeCrossfade) {
      const userId = Number(session.user.id);
      if (!(await updateSongsetEdgeCrossfade(id, userId, parsed.data.edgeCrossfade))) {
        return NextResponse.json({ error: "Generated Transition location not found" }, { status: 404 });
      }
      return NextResponse.json(await getSongsetEditorData(id, userId), {
        headers: { "Cache-Control": "no-store" },
      });
    }
    if (parsed.data.boundary) {
      const { target, ...patch } = parsed.data.boundary;
      if (
        process.env.SOW_SONGSET_BOUNDARIES_ENABLED !== "1" &&
        patch.takeId !== null
      ) {
        return NextResponse.json({ code: "GLUE_NOT_CONFIGURED" }, { status: 409 });
      }
      const { updateSongsetBoundary } = await import("@/lib/glue/boundaries");
      const result = await updateSongsetBoundary(id, Number(session.user.id), target, patch);
      if (result === "not-found") return NextResponse.json({ error: "Songset not found" }, { status: 404 });
      if (result === "stale") {
        return NextResponse.json(
          { code: "GLUE_STALE_SNAPSHOT", error: "The saved inputs for this Generated Transition changed." },
          { status: 409 },
        );
      }
      return NextResponse.json(await getSongsetEditorData(id, Number(session.user.id)), {
        headers: { "Cache-Control": "no-store" },
      });
    }
    const songset = await updateSongset(id, Number(session.user.id), parsed.data);

    if (!songset) {
      return NextResponse.json({ error: "Songset not found" }, { status: 404 });
    }

    return NextResponse.json(songset);
  } catch (error) {
    console.error("Error updating songset:", error);
    return NextResponse.json(
      { error: "Failed to update songset" },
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

    const { id } = await params;
    const deleted = await deleteSongsetWithGlue(id, Number(session.user.id));

    if (!deleted) {
      return NextResponse.json({ error: "Songset not found" }, { status: 404 });
    }

    return NextResponse.json({ success: true });
  } catch (error) {
    if (error instanceof GlueJobRequestError) {
      return NextResponse.json(
        { code: error.code, message: error.message },
        { status: error.status }
      );
    }
    console.error("Error deleting songset:", error);
    return NextResponse.json(
      { error: "Failed to delete songset" },
      { status: 500 }
    );
  }
}
