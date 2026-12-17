// Root ESLint config, shared by client/ and web/ (same rules as Bridge).
import js from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "**/node_modules/**",
      "**/.next/**",
      "**/dist/**",
      "**/next-env.d.ts",
      "**/generated/**",
      "demo/templates/**",
    ],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    rules: {
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/consistent-type-imports": "error",
    },
  },
  {
    // The core console never imports a module's pages (docs/modules.md): they are copied in by
    // web/scripts/modules.mjs, and a build without the module (the Community console) has none.
    files: ["web/src/**/*.{ts,tsx}"],
    ignores: ["web/src/app/(app)/(modules)/**", "web/src/app/(public-modules)/**"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              regex: "\\((public-)?modules\\)",
              message: "The core never imports a module's pages; a module imports the core.",
            },
          ],
        },
      ],
    },
  },
);
