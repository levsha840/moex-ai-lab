import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  serverExternalPackages: ["@electric-sql/pglite", "pg", "undici"],
  outputFileTracingIncludes: {
    "/*": ["./certs/**/*"],
  },
};

export default nextConfig;
