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
    domains: ['localhost', 'source.dclink.com.ua', 'gadgeto.com.ua'],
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
