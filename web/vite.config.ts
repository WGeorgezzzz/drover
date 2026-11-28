import { defineConfig } from "vite";
import tailwind from "@tailwindcss/vite";
export default defineConfig({
  plugins: [tailwind()],
  server: { proxy: { "/api": { target: "http://127.0.0.1:3020", ws: true } } },
});
