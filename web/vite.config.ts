import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import { defineConfig } from "vite";

export default defineConfig({
  base: "/app/",
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  // Everything stays a file of its own: the content security policy refuses inlined data: fonts.
  build: { assetsInlineLimit: 0 },
  server: { host: "127.0.0.1", proxy: { "/v1": "http://127.0.0.1:47200" } },
  // `vite preview` checks the build under the same policy the API sends (apps/api/web.py).
  preview: { host: "127.0.0.1", headers: { "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'" } },
});
