import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";

import { auth } from "@/lib/auth";
import { getGlueQuote, GlueQuoteError } from "@/lib/glue/quote";

// Target identity and generation length are explicit query facts; quota is a
// per-mode snapshot (spec: specs/async_ai_transition_with_slots_v2.md §4).
export const dynamic = "force-dynamic";

const beatsSchema = z.union([z.literal(2), z.literal(4), z.literal(8), z.literal(16)]);

const querySchema = z
  .object({
    target: z.enum(["junction", "intro", "outro"]).default("junction"),
    fromItemId: z.string().min(1),
    beats: beatsSchema,
  })
  .strict();

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const session = await auth.api.getSession({ headers: request.headers });
    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const search = request.nextUrl.searchParams;
    const parsed = querySchema.safeParse({
      fromItemId: search.get("fromItemId") ?? undefined,
      target: search.get("target") ?? undefined,
      beats: search.get("beats") === null ? undefined : Number(search.get("beats")),
    });
    if (!parsed.success) {
      return NextResponse.json(
        {
          code: "GLUE_INVALID_REQUEST",
          message: "Invalid quote request",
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
    const quote = await getGlueQuote({
      songsetId: id,
      userId: Number(session.user.id),
      fromItemId: parsed.data.fromItemId,
      target: parsed.data.target,
      beats: parsed.data.beats,
    });
    if (quote === null) {
      return NextResponse.json({ error: "Songset or item not found" }, { status: 404 });
    }
    return NextResponse.json(quote);
  } catch (error) {
    if (error instanceof GlueQuoteError) {
      return NextResponse.json(
        { code: error.code, message: error.message },
        { status: error.status }
      );
    }
    console.error("Error quoting Generated Transition:", error);
    return NextResponse.json(
      { code: "GLUE_QUOTE_FAILED", message: "Could not load the Generated Transition details." },
      { status: 500 }
    );
  }
}
