import localFont from "next/font/local";

/*
 * The Tempa design system's three families (docs/design-system), self-hosted so `next build` makes no network
 * call (next/font/google broke Bridge builds). Archivo, Hanken Grotesk and Martian Mono are OFL; the licences sit
 * beside the files in src/fonts. Archivo is the variable file with both axes: headlines are widened with
 * font-stretch (112% to 125%).
 */

export const archivo = localFont({
  src: [{ path: "../fonts/Archivo-wdth-wght.woff2", weight: "100 900", style: "normal" }],
  declarations: [{ prop: "font-stretch", value: "62% 125%" }],
  variable: "--font-archivo",
  display: "swap",
});

export const hankenGrotesk = localFont({
  src: [
    { path: "../fonts/HankenGrotesk-400.woff2", weight: "400", style: "normal" },
    { path: "../fonts/HankenGrotesk-500.woff2", weight: "500", style: "normal" },
    { path: "../fonts/HankenGrotesk-600.woff2", weight: "600", style: "normal" },
  ],
  variable: "--font-hanken",
  display: "swap",
});

export const martianMono = localFont({
  src: [
    { path: "../fonts/MartianMono-400.woff2", weight: "400", style: "normal" },
    { path: "../fonts/MartianMono-500.woff2", weight: "500", style: "normal" },
  ],
  variable: "--font-martian",
  display: "swap",
});

export const fontVariables = [archivo.variable, hankenGrotesk.variable, martianMono.variable].join(" ");
