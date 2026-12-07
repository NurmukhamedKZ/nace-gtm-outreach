import path from "node:path";
import type { NextConfig } from "next";

const repoRoot = path.join(process.cwd(), "..");

const nextConfig: NextConfig = {
  // ship pipeline/facts.yaml with the Inbox so claim tooltips show fact text when deployed
  outputFileTracingRoot: repoRoot,
  outputFileTracingIncludes: { "/": ["../pipeline/facts.yaml"] },
  turbopack: {
    root: repoRoot,
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
