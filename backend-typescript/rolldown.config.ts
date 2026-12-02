import { defineConfig } from "rolldown";

export default defineConfig({
  input: "src/main.ts",
  platform: "node",
  // Dependencies stay in node_modules: the bundle holds only this project's code.
  external: /^[^./]/,
  output: { file: "dist/main.js", format: "esm", sourcemap: true },
});
