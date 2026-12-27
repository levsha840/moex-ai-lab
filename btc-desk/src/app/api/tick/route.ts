import { NextResponse } from "next/server";
import { tick } from "@/lib/engine";

export const dynamic = "force-dynamic";

export async function POST() {
  await tick();
  return NextResponse.json({ ok: true });
}

export async function GET() {
  await tick();
  return NextResponse.json({ ok: true });
}
