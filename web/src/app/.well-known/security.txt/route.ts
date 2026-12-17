import { NextResponse } from "next/server";
import { securityTxt, securityTxtSettings } from "@/lib/security-txt";

export const dynamic = "force-dynamic";

/** RFC 9116 (TEMPA-129): public, no sign-in. 404 until TEMPA_WEB_SECURITY_CONTACT is set (SECURITY.md). */
export function GET() {
  const settings = securityTxtSettings(process.env, new Date());
  if (!settings) {
    return new NextResponse("Not found\n", {
      status: 404,
      headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
    });
  }
  return new NextResponse(securityTxt(settings), {
    headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=3600" },
  });
}
