import { NextResponse, type NextRequest } from "next/server";
import { contactOutcome, contactRequest, submitContact } from "@/lib/contact";
import { requestOrigin, sameOriginPost } from "@/lib/origin";

export const dynamic = "force-dynamic";

/**
 * The contact form's post (TEMPA-109), public and same-origin only: forwarded to tempa-api's
 * `POST /v1/contact` (validation, the limit per address, the honeypot, Bridge), then back to `/contact` with
 * `sent` or an error code. No cookie is set and the visitor's data never goes into a URL.
 */
export async function POST(request: NextRequest) {
  const origin = requestOrigin(request);
  const back = (query: Record<string, string>) => {
    const url = new URL("/contact", origin);
    for (const [key, value] of Object.entries(query)) url.searchParams.set(key, value);
    return NextResponse.redirect(url, 303);
  };
  if (!sameOriginPost(request)) return back({ error: "cross_site" });
  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return back({ error: "invalid" });
  }
  const body = contactRequest(form);
  if (!body) return back({ error: "invalid" });
  try {
    await submitContact(body, request.headers.get("x-forwarded-for"));
    return back(contactOutcome(null));
  } catch (err) {
    return back(contactOutcome(err));
  }
}
