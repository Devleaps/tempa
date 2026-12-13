import { redirect } from "next/navigation";
import { firstSettingsHref } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { tenantOwner } from "@/lib/nav";
import { getViewer } from "@/lib/server-api";

type Props = { searchParams: Promise<Record<string, string | string[] | undefined>> };

/**
 * Settings in the menu: for platform owners of the whole tenant the first Settings page (a module's, or the
 * core's limits and retention); else sign-in and domains. The query goes along (an old Config link's, such as a
 * return from a module's checkout), and the browser keeps the anchor.
 */
export default async function SettingsPage({ searchParams }: Props) {
  const me = await getViewer();
  if (!me) return null;
  const target = tenantOwner(me.roles)
    ? firstSettingsHref(moduleLinks("settingsLinks", me))
    : "/settings/sign-in";
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(await searchParams)) {
    for (const one of Array.isArray(value) ? value : value === undefined ? [] : [value])
      query.append(key, one);
  }
  redirect(query.size ? `${target}?${query}` : target);
}
