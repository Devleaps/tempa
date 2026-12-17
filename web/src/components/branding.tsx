import { POWERED_BY, brandLogos, type Branding } from "@/lib/branding";
import { TempaMark } from "./brand";
import { cn } from "./ui";

/**
 * A branded client's logo (#676), in the variant for the ground it is on: the dark-ground logo in the dark
 * mode, the light-ground one in the light mode and in print (globals.css, `.tempa-brand-logo-*`). Served from
 * this app's origin. Nothing when the client has no logo: its name shows instead.
 */
export function BrandLogo({ branding, className }: { branding: Branding; className?: string }) {
  const logos = brandLogos(branding);
  if (!logos.dark || !logos.light) return null;
  const size = cn("h-6 w-auto max-w-40 object-contain object-left", className);
  return (
    <>
      <img src={logos.dark} alt={branding.display_name} className={cn("tempa-brand-logo-dark", size)} />
      <img src={logos.light} alt={branding.display_name} className={cn("tempa-brand-logo-light", size)} />
    </>
  );
}

/** The client's logo and display name, for the top of a branded page or report. */
export function BrandHeader({ branding, className }: { branding: Branding; className?: string }) {
  return (
    <div className={cn("flex min-w-0 items-center gap-3", className)} data-testid="brand-header">
      <BrandLogo branding={branding} className="h-8" />
      <span className="truncate font-display text-lg font-extrabold tracking-[-0.01em] text-fg">
        {branding.display_name}
      </span>
    </div>
  );
}

/**
 * "Powered by Tempa · Devleaps" on every branded surface. There is no prop or setting that hides it: it renders
 * whenever a branding is shown.
 */
export function PoweredBy({ className }: { className?: string }) {
  return (
    <p
      className={cn("flex items-center gap-1.5 text-[11px] leading-tight text-fg-subtle", className)}
      data-powered-by=""
    >
      <TempaMark className="h-2.5" />
      <span>{POWERED_BY}</span>
    </p>
  );
}
