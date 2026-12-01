import type { NextConfig } from "next";

// Static export: the FastAPI backend serves these files, so production is a
// single origin (no CORS, SSE goes straight through). In `next dev`, set
// NEXT_PUBLIC_API_BASE=http://localhost:8000.
const nextConfig: NextConfig = {
  output: "export",
  agentRules: false,
  images: { unoptimized: true },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
