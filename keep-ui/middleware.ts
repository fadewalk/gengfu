import { NextResponse } from "next/server";
import { getApiURL } from "@/utils/apiUrl";
import { config as authConfig } from "@/auth.config";
import NextAuth from "next-auth";
import { AuthType, normalizeAuthType } from "@/utils/authenticationType";

const { auth } = NextAuth(authConfig);

// Helper function to detect mobile devices
function isMobileDevice(userAgent: string): boolean {
  return /Mobile|Android|iP(hone|od)|IEMobile|BlackBerry|Kindle|Silk-Accelerated|(hpw|web)OS|Opera M(obi|ini)/.test(
    userAgent
  );
}

export const middleware = auth(async (request) => {
  const { pathname, searchParams } = request.nextUrl;

  // Normalize AUTH_TYPE with the same backward compatibility mapping as
  // getConfig.ts (NO_AUTH -> NOAUTH, SINGLE_TENANT -> DB, MULTI_TENANT ->
  // AUTH0, default NOAUTH). Without this, docker-compose files passing
  // AUTH_TYPE=NO_AUTH would wrongly redirect users to /signin.
  const authType = normalizeAuthType(process.env.AUTH_TYPE);

  // Handle /backend/ proxy rewrites BEFORE auth checks so NOAUTH mode works.
  // When AUTH_TYPE=NOAUTH, the early return below would skip this rewrite.
  // Use manual fetch with extended timeout instead of NextResponse.rewrite()
  // to avoid ECONNRESET on slow endpoints like /incidents/report (30-45s LLM calls).
  if (pathname.startsWith("/backend/")) {
    const apiUrl = getApiURL();
    const newURL = pathname.replace("/backend/", apiUrl + "/");
    const queryString = searchParams.toString();
    const urlWithQuery = queryString ? `${newURL}?${queryString}` : newURL;

    console.log(`Proxying ${pathname} to ${urlWithQuery}`);

    const headers = new Headers(request.headers);
    headers.delete("host");

    const fetchOptions: RequestInit = {
      method: request.method,
      headers,
    };

    if (request.method !== "GET" && request.method !== "HEAD") {
      fetchOptions.body = request.body;
      // @ts-expect-error - duplex is needed for streaming request body
      fetchOptions.duplex = "half";
    }

    try {
      const backendResponse = await fetch(urlWithQuery, {
        ...fetchOptions,
        signal: AbortSignal.timeout(120000), // 2 minute timeout for slow LLM endpoints
      });

      const responseHeaders = new Headers();
      backendResponse.headers.forEach((value, key) => {
        const lower = key.toLowerCase();
        if (lower !== "transfer-encoding" && lower !== "content-encoding") {
          responseHeaders.set(key, value);
        }
      });

      return new Response(backendResponse.body, {
        status: backendResponse.status,
        statusText: backendResponse.statusText,
        headers: responseHeaders,
      });
    } catch (error: unknown) {
      const message =
        error instanceof Error ? error.message : "Unknown proxy error";
      console.error(`Proxy error for ${pathname}:`, message);
      return new Response(
        JSON.stringify({ error: "Proxy error", detail: message }),
        {
          status: 502,
          headers: { "Content-Type": "application/json" },
        }
      );
    }
  }

  if (authType === AuthType.NOAUTH) {
    return NextResponse.next();
  }

  // go to temporary placeholder for mobile devices
  const userAgent = request.headers.get("user-agent") || "";
  if (
    isMobileDevice(userAgent) &&
    !pathname.startsWith("/mobile") &&
    process.env.KEEP_READ_ONLY === "true"
  ) {
    return NextResponse.redirect(new URL("/mobile", request.url));
  }

  const session = await auth();
  const role = session?.userRole;
  const isAuthenticated = !!request.auth;
  // Keep it on header so it can be used in server components
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-url", request.url);

  // Allow mobile route to pass through
  if (pathname.startsWith("/mobile")) {
    return NextResponse.next();
  }

  // If not authenticated and not on signin page, redirect to signin
  if (
    !isAuthenticated &&
    !pathname.startsWith("/signin") &&
    !pathname.startsWith("/error") &&
    !pathname.startsWith("/api/healthcheck")
  ) {
    const redirectTo = request.nextUrl.href || "/incidents";
    console.log(
      `Redirecting ${pathname} to signin page because user is not authenticated`
    );
    return NextResponse.redirect(
      new URL(`/signin?callbackUrl=${redirectTo}`, request.url)
    );
  }

  // If authenticated and on signin page, redirect to incidents
  if (isAuthenticated && pathname.startsWith("/signin")) {
    const redirectTo =
      request.nextUrl.searchParams.get("callbackUrl") || "/incidents";
    console.log(
      `Redirecting to ${redirectTo} because user try to get /signin but already authenticated`
    );
    return NextResponse.redirect(new URL(redirectTo, request.url));
  }

  // Role-based routing (NOC users)
  if (role === "noc" && !pathname.startsWith("/alerts")) {
    return NextResponse.redirect(new URL("/alerts/feed", request.url));
  }

  // Allow all other authenticated requests
  console.log("Allowing request to pass through", request.url);
  console.log("Request URL: ", request.url);

  return NextResponse.next({
    request: {
      // Apply new request headers
      headers: requestHeaders,
    },
  });
});

// Update the matcher to handle static files and public routes
export const config = {
  matcher: [
    /*
     * Match all request paths except for the ones starting with:
     * - api (API routes)
     * - keep_big.svg (logo)
     * - keep.svg (logo)
     * - keep.png (logo)
     * - gnip.webp (logo)
     * - api/aws-marketplace (aws marketplace)
     * - api/auth (auth)
     * - monitoring (monitoring)
     * - _next/static (static files)
     * - _next/image (image optimization files)
     * - favicon.ico (favicon file)
     * - icons (providers' logos)
     * - api/provider-images (provider icons)
     * - public static assets (png, jpg, jpeg, gif, webp, svg, ico)
     */
    "/((?!keep_big\\.svg$|keep\\.png$|gnip\\.webp|api/aws-marketplace$|api/auth|monitoring|_next/static|_next/image|favicon\\.ico|icons|music|keep\\.svg|api/provider-images|.*\\.(?:png|jpg|jpeg|gif|webp|ico)$).*)",
  ],
};
