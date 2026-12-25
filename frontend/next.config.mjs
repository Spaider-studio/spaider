// The Studio is built in two ways. As plain files it is served by the API itself, on the same address,
// without Node (`npm run build:static`). As a server it runs in its own container and passes /api on.
const asFiles = process.env.STUDIO_BUILD === "static";

/** @type {import('next').NextConfig} */
const server = {
  output: "standalone",
  images: { unoptimized: true },
  // route.server.ts files exist only here. With plain files the API answers those paths.
  pageExtensions: ["tsx", "server.ts"],
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${process.env.BACKEND_API_URL ?? process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api"}/:path*`,
      },
    ];
  },
};

/** @type {import('next').NextConfig} */
const files = {
  output: "export",
  pageExtensions: ["tsx"],
  // The page and the API have the same address.
  env: { NEXT_PUBLIC_BACKEND_URL: "/api/v1" },
};

export default asFiles ? files : server;
