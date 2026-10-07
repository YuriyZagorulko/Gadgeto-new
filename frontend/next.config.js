/** @type {import('next').NextConfig} */
const createNextIntlPlugin = require('next-intl/plugin');
const withNextIntl = createNextIntlPlugin();

// Server-only backend origin, used as the rewrite target for `/api/*` and
// `/media/*`. Rewrites run *inside the Next.js server*, so this must be the
// Docker-internal service name (`backend`) — never the public
// `NEXT_PUBLIC_API_URL`, which would make Next.js call back to itself through
// the public domain and loop.
//
// `NEXT_PUBLIC_API_URL` is kept as a fallback so existing Docker dev setups
// (which only set NEXT_PUBLIC_API_URL) keep working unchanged.
const BACKEND_URL = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://localhost:8000'
).replace(/\/+$/, '');

const nextConfig = {
  output: 'standalone',
  images: {
    remotePatterns: [
      { protocol: 'https', hostname: 'source.dclink.com.ua', pathname: '/images/**' },
      { protocol: 'http', hostname: 'www.erc.ua', pathname: '/i/**' },
      // New ERC imports normalise to the current HTTPS origin (see
      // _normalize_supplier_image_url in backend/app/imports/import_runner.py).
      // The legacy http pattern above stays until the existing product_images
      // rows are migrated; remove it only after that backfill.
      { protocol: 'https', hostname: 'service-fw.erc.ua', pathname: '/i/**' },
      { protocol: 'https', hostname: 'b2b.yugcontract.ua', pathname: '/fileslibrary/**' },
      { protocol: 'https', hostname: 'cdn.it-link.ua', pathname: '/assets/**' },
      { protocol: 'http', hostname: 'localhost', pathname: '/**' },
    ],
  },
  async rewrites() {
    return [
      {
        source: '/api/:path*',
        destination: `${BACKEND_URL}/api/v1/:path*`,
      },
      {
        // Serve uploaded media through the backend static mount
        source: '/media/:path*',
        destination: `${BACKEND_URL}/media/:path*`,
      },
      {
        // Serve generated export feeds (Prom.ua `prom.xml`, Google Merchant)
        // through the backend's `/static` StaticFiles mount
        // (`backend/app/main.py`). Without this rewrite
        // `https://gadgeto.com.ua/static/exports/prom.xml` lands on the
        // Next.js storefront, which has no such page -> 404. Mirrors the
        // `/media/*` rewrite above: same backend, same static-serving pattern.
        source: '/static/:path*',
        destination: `${BACKEND_URL}/static/:path*`,
      },
    ];
  },
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          {
            key: 'X-Frame-Options',
            value: 'DENY',
          },
          {
            key: 'X-Content-Type-Options',
            value: 'nosniff',
          },
          {
            key: 'Referrer-Policy',
            value: 'strict-origin-when-cross-origin',
          },
        ],
      },
    ];
  },
};

module.exports = withNextIntl(nextConfig);
