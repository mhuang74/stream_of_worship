import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  transpilePackages: ["@sow/changelog"],
  output: "export",
  images: { unoptimized: true },
};

export default nextConfig;
