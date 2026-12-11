"use client";

import { signIn, getProviders } from "next-auth/react";
import { Text, TextInput, Button } from "@tremor/react";
import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { authenticate, revalidateAfterAuth } from "@/app/actions/authactions";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import "../../globals.css";

export interface Provider {
  id: string;
  name: string;
  type: string;
  signinUrl: string;
  callbackUrl: string;
}

export interface Providers {
  auth0?: Provider;
  credentials?: Provider;
  keycloak?: Provider;
  "microsoft-entra-id"?: Provider;
  okta?: Provider;
  onelogin?: Provider;
  oidc?: Provider;
}

interface SignInFormInputs {
  username: string;
  password: string;
}

export default function SignInForm({
  params,
  searchParams,
}: {
  params?: { amt: string };
  searchParams: { [key: string]: string | string[] | undefined };
}) {
  console.log("Init SignInForm");
  const t = useTranslations("auth.login");
  const tErrors = useTranslations("auth.errors");
  const [providers, setProviders] = useState<Providers | null>(null);
  const [isRedirecting, setIsRedirecting] = useState(false);
  const [useLdap, setUseLdap] = useState(true); // Default to LDAP login
  const router = useRouter();

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
    setError,
  } = useForm<SignInFormInputs>();

  useEffect(() => {
    async function fetchProviders() {
      const response = await getProviders();
      setProviders(response as Providers);
    }
    fetchProviders();
  }, []);

  useEffect(() => {
    console.log("Checking providers");
    console.log("Search params:", searchParams);
    if (providers) {
      console.log("Providers:", providers);
      if (providers.auth0) {
        console.log("Signing in with auth0 provider");
        if (params?.amt) {
          signIn(
            "auth0",
            { callbackUrl: "/" },
            { acr_values: `amt:${params.amt}` }
          );
        } else {
          signIn("auth0", { callbackUrl: "/" });
        }
      } else if (providers.keycloak) {
        console.log("Signing in with keycloak provider");
        signIn("keycloak", { callbackUrl: "/" });
      } else if (providers.okta) {
        console.log("Signing in with Okta provider");
        signIn("okta", { callbackUrl: "/" });
      } else if (providers["microsoft-entra-id"]) {
        console.log("Signing in with Azure AD provider");
        signIn("microsoft-entra-id", { callbackUrl: "/" });
      } else if (providers.onelogin) {
        console.log("Signing in with OneLogin provider");
        signIn("onelogin", { callbackUrl: "/" });
      } else if (providers.oidc) {
        console.log("Signing in with generic OIDC provider");
        signIn("oidc", { callbackUrl: "/" });
      } else if (
        providers.credentials &&
        providers.credentials.name === "OAuth2Proxy"
      ) {
        console.log("Signing in with OAuth2Proxy provider");
        signIn("credentials", { callbackUrl: "/" });
      } else if (
        providers.credentials &&
        providers.credentials.name == "NoAuth"
      ) {
        console.log("Signing in with no auth provider");
        console.log("URL:", window.location.href);
        console.log("Raw search params:", window.location.search);

        // Parse the query params manually
        // Shahar: I'm not sure why this is needed, but I'm keeping it for now
        const urlParams = new URLSearchParams(window.location.search);
        const callbackUrl = urlParams.get("callbackUrl") || "";
        const tenantId = new URLSearchParams(
          callbackUrl?.split("?")[1] || ""
        ).get("tenantId");

        console.log("Manual parsing - callbackUrl:", callbackUrl);
        console.log("Manual parsing - tenantId:", tenantId);

        // If tenantId is present in query params, add it to the callback URL
        const callbackWithTenant = tenantId
          ? `${callbackUrl}${
              callbackUrl.includes("?") ? "&" : "?"
            }tenantId=${tenantId}`
          : callbackUrl;

        signIn("credentials", {
          callbackUrl: callbackWithTenant,
        });
      } else {
        console.log("No providers found");
      }
    }
  }, [providers, params, searchParams]);

  const onSubmit = async (data: SignInFormInputs) => {
    try {
      console.log(
        `Authenticating with credentials provider (auth_method: ${useLdap ? "ldap" : "db"})`
      );
      const result = await authenticate(
        data.username,
        data.password,
        useLdap ? "ldap" : "db"
      );

      if (!result) {
        setError("root", {
          message: tErrors("unexpected"),
        });
        return;
      }

      if (!result.success) {
        setError("root", {
          message: result.error,
        });
        return;
      }

      // Set redirecting state before navigation
      setIsRedirecting(true);

      // Add a small delay before redirect to ensure state update
      await new Promise((resolve) => setTimeout(resolve, 100));
      router.replace("/incidents");

      // Disable form interactions during redirect
      await revalidateAfterAuth();
    } catch (error) {
      setError("root", {
        message: (error as Error)?.message || tErrors("unexpected"),
      });
      setIsRedirecting(false);
    }
  };

  // Show loading state during redirect
  if (isRedirecting) {
    console.log("Redirecting...");
    return (
      <Text className="text-tremor-title h-full flex items-center justify-center font-bold text-tremor-content-strong">
        {t("authSuccess")}
      </Text>
    );
  }

  if (providers?.credentials) {
    console.log("Rendering form");
    return (
      <>
        <Text className="text-tremor-title font-bold text-tremor-content-strong">
          {t("title")}
        </Text>

        {/* Auth method toggle: Internal vs LDAP */}
        <div className="inline-flex rounded-md border border-tremor-border bg-tremor-background-subtle p-0.5 gap-0.5">
          <button
            type="button"
            onClick={() => setUseLdap(false)}
            className={`text-sm px-4 py-1.5 rounded-md font-medium transition-colors whitespace-nowrap ${
              !useLdap
                ? "bg-orange-500 text-white shadow-sm"
                : "text-tremor-content-subtle hover:text-tremor-content-strong hover:bg-tremor-background"
            }`}
          >
            内置账号
          </button>
          <button
            type="button"
            onClick={() => setUseLdap(true)}
            className={`text-sm px-4 py-1.5 rounded-md font-medium transition-colors whitespace-nowrap ${
              useLdap
                ? "bg-orange-500 text-white shadow-sm"
                : "text-tremor-content-subtle hover:text-tremor-content-strong hover:bg-tremor-background"
            }`}
          >
            AD/LDAP
          </button>
        </div>

        <form className="w-full space-y-6" onSubmit={handleSubmit(onSubmit)}>
          {errors.root && (
            <div className="w-full rounded-md bg-red-50 p-4">
              <Text className="text-sm text-red-500 text-center">
                {errors.root.message}
              </Text>
            </div>
          )}
          <div className="space-y-2">
            <Text className="text-tremor-default font-medium text-tremor-content-strong">
              {t("username")}
            </Text>
            <TextInput
              {...register("username", {
                required: t("usernameRequired"),
              })}
              type="text"
              placeholder={t("usernamePlaceholder")}
              className="w-full"
              error={!!errors.username}
              disabled={isSubmitting || isRedirecting}
            />
            {errors.username && (
              <Text className="text-sm text-red-500 mt-1">
                {errors.username.message}
              </Text>
            )}
          </div>

          <div className="space-y-2">
            <Text className="text-tremor-default font-medium text-tremor-content-strong">
              {t("password")}
            </Text>
            <TextInput
              {...register("password", {
                required: t("passwordRequired"),
              })}
              type="password"
              placeholder={t("passwordPlaceholder")}
              className="w-full"
              error={!!errors.password}
              disabled={isSubmitting || isRedirecting}
            />
            {errors.password && (
              <Text className="text-sm text-red-500 mt-1">
                {errors.password.message}
              </Text>
            )}
          </div>

          <Button
            type="submit"
            size="lg"
            color="orange"
            variant="primary"
            className="w-full"
            disabled={isSubmitting || isRedirecting}
            loading={isSubmitting || isRedirecting}
          >
            {isSubmitting
              ? t("submitting")
              : isRedirecting
              ? t("redirecting")
              : t("submit")}
          </Button>
        </form>
      </>
    );
  }

  return (
    <Text className="h-full flex items-center justify-center text-tremor-title font-bold text-tremor-content-strong">
      {t("redirectToAuth")}
    </Text>
  );
}
