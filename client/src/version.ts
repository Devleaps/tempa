declare const __TEMPA_VERSION__: string | undefined;

export const VERSION: string = typeof __TEMPA_VERSION__ === "string" ? __TEMPA_VERSION__ : "0.0.0-dev";
