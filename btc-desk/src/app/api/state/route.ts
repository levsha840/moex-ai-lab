import { NextResponse } from "next/server";
import { snapshot } from "@/lib/engine";

export const dynamic = "force-dynamic";

export async function GET() {
  const state = await snapshot();
  return NextResponse.json(state, { headers: { "cache-control": "no-store" } });
}
