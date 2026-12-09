import path from 'node:path';
import type { NextConfig } from 'next';

// Static export: Electron serves ./out from app://shell/. Nothing at runtime needs a Next server.
const config: NextConfig = {
  output: 'export',
  images: { unoptimized: true },
  transpilePackages: ['@acc/contracts'],
  reactStrictMode: true,
  devIndicators: false,
  turbopack: { root: path.resolve(process.cwd(), '..', '..') },
};

export default config;
