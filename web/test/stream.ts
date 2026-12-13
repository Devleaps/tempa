import { createElement, type ReactNode } from "react";
import { renderToReadableStream } from "react-dom/server";

/** React separates adjacent text with empty comments ("Loading <!-- -->the board"). */
function plain(html: string): string {
  return html.replaceAll("<!-- -->", "");
}

/**
 * What the server has streamed of a page after `ms` (#674): the shell and every part that settled by then. A
 * part whose data never comes still shows its placeholder.
 */
export async function streamed(node: ReactNode, ms = 300): Promise<string> {
  // Inside an element, as in the app's layout: React holds back a shell that is only a fragment ending in a
  // pending boundary until something settles.
  const stream = await renderToReadableStream(createElement("main", null, node));
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  const deadline = Date.now() + ms;
  let html = "";
  while (Date.now() < deadline) {
    const left = deadline - Date.now();
    const next = await Promise.race([
      reader.read(),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), left)),
    ]);
    if (next === null || next.done) break;
    html += decoder.decode(next.value);
  }
  void reader.cancel();
  return plain(html);
}

/** The whole page once every part has settled, each in its place. */
export async function settled(node: ReactNode): Promise<string> {
  const stream = await renderToReadableStream(node);
  await stream.allReady;
  return plain(await new Response(stream).text());
}
