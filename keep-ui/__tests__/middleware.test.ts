import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { middleware } from "../middleware";
import {
  AuthType,
  MULTI_TENANT,
  NO_AUTH,
  SINGLE_TENANT,
  normalizeAuthType,
} from "@/utils/authenticationType";

// middleware.ts wraps its logic in next-auth's `auth(handler)`. The mocked
// `auth` returns the handler itself so tests can invoke the middleware logic
// directly, and returns `null` (no session) when called without a handler.
jest.mock("next-auth", () => ({
  __esModule: true,
  default: () => ({
    auth: (handler?: unknown) => {
      if (typeof handler === "function") {
        return handler;
      }
      return null;
    },
  }),
}));

// The real auth.config.ts reads env vars and pulls in every auth provider
// package; it has no bearing on the middleware gating behavior under test.
jest.mock("@/auth.config", () => ({ config: {} }));

// The middleware only calls NextResponse.next()/redirect(); track them with
// mocks so assertions don't depend on the real Next.js server runtime.
jest.mock("next/server", () => ({
  NextResponse: {
    next: jest.fn(() => ({ __type: "next" })),
    redirect: jest.fn((url: URL) => ({ __type: "redirect", url })),
  },
}));

const nextMock = NextResponse.next as unknown as jest.Mock;
const redirectMock = NextResponse.redirect as unknown as jest.Mock;

// The mocked `auth` returns the middleware handler unwrapped, but its
// NextAuth type is a union of route handler signatures (expected 2 args).
// Cast to a simple single-argument middleware invoker for the tests.
const invokeMiddleware = (request: NextRequest) =>
  (middleware as unknown as (request: NextRequest) => Promise<unknown>)(
    request
  );

function createRequest(pathname = "/incidents", auth?: unknown): NextRequest {
  const url = new URL(`http://localhost:3000${pathname}`);
  return {
    url: url.href,
    method: "GET",
    headers: new Headers({ "user-agent": "jest" }),
    nextUrl: url,
    auth,
  } as unknown as NextRequest;
}

describe("normalizeAuthType backward compatibility", () => {
  it.each<[string | undefined | null, AuthType]>([
    [NO_AUTH, AuthType.NOAUTH],
    ["no_auth", AuthType.NOAUTH],
    ["NOAUTH", AuthType.NOAUTH],
    [SINGLE_TENANT, AuthType.DB],
    ["single_tenant", AuthType.DB],
    [MULTI_TENANT, AuthType.AUTH0],
    ["multi_tenant", AuthType.AUTH0],
    ["DB", AuthType.DB],
    ["LDAP", AuthType.LDAP],
    ["OIDC", AuthType.OIDC],
    ["GARBAGE", AuthType.NOAUTH],
    [undefined, AuthType.NOAUTH],
    [null, AuthType.NOAUTH],
    ["", AuthType.NOAUTH],
  ])("maps %s to %s", (rawAuthType, expected) => {
    expect(normalizeAuthType(rawAuthType)).toBe(expected);
  });
});

describe("middleware auth gating", () => {
  const originalAuthType = process.env.AUTH_TYPE;
  const originalReadOnly = process.env.KEEP_READ_ONLY;

  beforeEach(() => {
    jest.clearAllMocks();
    delete process.env.AUTH_TYPE;
    delete process.env.KEEP_READ_ONLY;
  });

  afterAll(() => {
    if (originalAuthType === undefined) {
      delete process.env.AUTH_TYPE;
    } else {
      process.env.AUTH_TYPE = originalAuthType;
    }
    if (originalReadOnly === undefined) {
      delete process.env.KEEP_READ_ONLY;
    } else {
      process.env.KEEP_READ_ONLY = originalReadOnly;
    }
  });

  it("AUTH_TYPE=NOAUTH lets requests pass without redirecting", async () => {
    process.env.AUTH_TYPE = "NOAUTH";

    const response = await invokeMiddleware(createRequest());

    expect(redirectMock).not.toHaveBeenCalled();
    expect(nextMock).toHaveBeenCalledTimes(1);
    expect(response).toEqual({ __type: "next" });
  });

  it("AUTH_TYPE=NO_AUTH (docker-compose default) does not redirect to /signin", async () => {
    process.env.AUTH_TYPE = "NO_AUTH";

    const response = await invokeMiddleware(createRequest());

    expect(redirectMock).not.toHaveBeenCalled();
    expect(nextMock).toHaveBeenCalledTimes(1);
    expect(response).toEqual({ __type: "next" });
  });

  it("AUTH_TYPE=no_auth (lowercase) does not redirect to /signin", async () => {
    process.env.AUTH_TYPE = "no_auth";

    await invokeMiddleware(createRequest());

    expect(redirectMock).not.toHaveBeenCalled();
    expect(nextMock).toHaveBeenCalledTimes(1);
  });

  it("AUTH_TYPE=DB redirects unauthenticated requests to /signin", async () => {
    process.env.AUTH_TYPE = "DB";

    await invokeMiddleware(createRequest());

    expect(nextMock).not.toHaveBeenCalled();
    expect(redirectMock).toHaveBeenCalledTimes(1);
    const redirectUrl = redirectMock.mock.calls[0][0] as URL;
    expect(redirectUrl).toBeInstanceOf(URL);
    expect(redirectUrl.pathname).toBe("/signin");
    expect(redirectUrl.searchParams.get("callbackUrl")).toBe(
      "http://localhost:3000/incidents"
    );
  });

  it("AUTH_TYPE=SINGLE_TENANT (legacy alias of DB) redirects unauthenticated requests", async () => {
    process.env.AUTH_TYPE = "SINGLE_TENANT";

    await invokeMiddleware(createRequest());

    expect(nextMock).not.toHaveBeenCalled();
    expect(redirectMock).toHaveBeenCalledTimes(1);
    const redirectUrl = redirectMock.mock.calls[0][0] as URL;
    expect(redirectUrl.pathname).toBe("/signin");
  });

  it("AUTH_TYPE=DB allows authenticated requests to pass through", async () => {
    process.env.AUTH_TYPE = "DB";

    await invokeMiddleware(
      createRequest("/incidents", { user: { email: "keep@example.com" } })
    );

    expect(redirectMock).not.toHaveBeenCalled();
    expect(nextMock).toHaveBeenCalledTimes(1);
  });
});