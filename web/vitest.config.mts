import path from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  // tsconfig keeps JSX for Next; component tests render it with the React runtime.
  esbuild: { jsx: "automatic" },
  resolve: {
    alias: {
      "@": path.join(import.meta.dirname, "src"),
      // server-only throws outside a React Server Components bundle; tests import those modules directly.
      "server-only": path.join(import.meta.dirname, "test", "server-only-stub.ts"),
    },
  },
  test: {
    include: ["src/**/*.test.ts", "src/**/*.test.tsx", "test/**/*.test.ts"],
    environment: "node",
  },
});
