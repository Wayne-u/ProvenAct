interface Env {
  ASSETS: Fetcher;
  BACKEND_ORIGIN: string;
  ORIGIN_TOKEN: string;
}

async function serveApp(request: Request, env: Env): Promise<Response> {
  const response = await env.ASSETS.fetch(new Request(new URL("/index.html", request.url)));
  const html = (await response.text()).replaceAll("__SITE_ORIGIN__", new URL(request.url).origin);
  const headers = new Headers(response.headers);
  headers.set("Content-Type", "text/html; charset=utf-8");
  headers.set("Cache-Control", "no-cache");
  return new Response(html, { status: response.status, headers });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/")) {
      const target = new URL(`${url.pathname}${url.search}`, env.BACKEND_ORIGIN);
      const headers = new Headers(request.headers);
      headers.set("X-Origin-Token", env.ORIGIN_TOKEN);
      return fetch(new Request(target, { method: request.method, headers, body: request.body, redirect: "manual" }));
    }
    if (url.pathname.startsWith("/assets/") || url.pathname === "/og.png") {
      return env.ASSETS.fetch(request);
    }
    return serveApp(request, env);
  },
};
