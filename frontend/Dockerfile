FROM node:20-alpine AS base

# Install dependencies only when needed
FROM base AS deps
RUN apk add --no-cache libc6-compat
WORKDIR /app

COPY package.json package-lock.json* ./
RUN npm ci

# Build stage
FROM deps AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Set environment for build
# NEXT_PUBLIC_API_URL is the *public* origin the BROWSER uses (inlined into the
# client bundle at BUILD time). It must be a real, publicly reachable URL —
# never a docker-internal hostname such as http://backend:8000.
ARG NEXT_PUBLIC_API_URL
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL

# Server-only rewrite target for `/api/*` and `/media/*` (next.config.js).
# NOT prefixed NEXT_PUBLIC_, so it is never inlined into the browser bundle.
# Production default is the Docker service name `backend`.
ARG BACKEND_INTERNAL_URL
ENV BACKEND_INTERNAL_URL=$BACKEND_INTERNAL_URL

# Public site origin for metadataBase / canonical / sitemap / JSON-LD.
# MUST be provided in production builds (https://gadgeto.com.ua); NEXT_PUBLIC_*
# values are baked into the client bundle at build time.
ARG NEXT_PUBLIC_SITE_URL
ENV NEXT_PUBLIC_SITE_URL=$NEXT_PUBLIC_SITE_URL

# Google Tag Manager container ID (existing property — do NOT create a new one).
# Baked into the client bundle at build time — provide via a Coolify build arg.
ARG NEXT_PUBLIC_GTM_ID
ENV NEXT_PUBLIC_GTM_ID=$NEXT_PUBLIC_GTM_ID

RUN npm run build

# Production stage
FROM base AS runner
WORKDIR /app

RUN addgroup --system --gid 1001 nodejs
RUN adduser --system --uid 1001 nextjs

# Copy built assets
# NOTE: `output: 'standalone'` does NOT include `public/` (nor `.env*`) — Next.js
# documents copying them into the runner stage explicitly. Without the line below
# every file under public/ (e.g. homepage category artwork) returns 404 in
# production even though it renders fine in `next dev`.
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/public ./public

USER nextjs

EXPOSE 3000

ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

CMD ["node", "server.js"]
