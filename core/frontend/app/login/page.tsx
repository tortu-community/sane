// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

import { Button, buttonVariants } from "@tortu-ai/sane-ui/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@tortu-ai/sane-ui/ui/card";
import { Input } from "@tortu-ai/sane-ui/ui/input";
import { Label } from "@tortu-ai/sane-ui/ui/label";
import { DemoSignInView } from "@/components/demo/Demo_Sign_In";
import { ApiError } from "@/lib/api/client";
import {
  demoSignIn,
  getProviders,
  isValidUsername,
  me,
  requestMagicLink,
  USERNAME_MAX_LENGTH,
  type ProvidersResponse,
} from "@/lib/api/auth";
import { syncLocaleCookie } from "@/lib/i18n/locale-cookie";
import { useAuthStore } from "@/lib/stores/auth";
import { isTwoStepChallenge, TWO_STEP_PATH } from "@/lib/auth/two-step";

type Mode = "login" | "register";
type T = ReturnType<typeof useTranslations<"sane">>;

const PASSWORD_MIN = 8;

function credentialsSchema(t: T, mode: Mode) {
  return z.object({
    email: z.string().email(t("validation.email")),
    // Only a sign-up asks for a username; sign-in leaves the field out.
    username:
      mode === "register"
        ? z.string().trim().refine(isValidUsername, t("validation.username"))
        : z.string(),
    password:
      mode === "login"
        ? z.string().min(1, t("validation.passwordRequired"))
        : z.string().min(PASSWORD_MIN, t("validation.passwordMin", { min: PASSWORD_MIN })),
  });
}

type FormValues = z.infer<ReturnType<typeof credentialsSchema>>;

// Notices surfaced from ?notice=... query parameters. The backend redirects
// to /login?notice=<key> after refused OAuth flows per contracts/auth-api.md.
// Unrecognized keys fall back to a generic refusal message so the UI never
// shows a raw "notice=foo" string.
const NOTICES = [
  "oauth_cancelled",
  "oauth_invalid",
  "oauth_rejected",
  "signup_closed",
  "account_deleted",
] as const;

function noticeMessage(t: T, key: string | null): string | null {
  if (key === null) return null;
  const known = NOTICES.find((notice) => notice === key);
  return known ? t(`login.notice.${known}`) : t("login.notice.default");
}

function oauthLabel(t: T, provider: string): string {
  if (provider === "google") return t("login.oauth.google");
  if (provider === "microsoft") return t("login.oauth.microsoft");
  if (provider === "authentik") return t("login.oauth.authentik");
  return t("login.oauth.other", { provider });
}

/** Wrong password (401) and taken email (409) get the screen's own words;
 * anything else (a taken username included) shows the server's message,
 * which is already translated. */
function submitErrorMessage(t: T, mode: Mode, err: unknown): string {
  if (!(err instanceof ApiError)) return t("common.somethingWrong");
  if (mode === "login" && err.status === 401) return t("login.errors.invalidCredentials");
  if (mode === "register" && err.status === 409 && err.code !== "username_taken") {
    return t("login.errors.emailTaken");
  }
  return err.detail;
}

const BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function oauthHref(provider: string): string {
  // Direct full-page navigation to the backend authorize endpoint.
  // Backend handles the redirect to the IdP; the callback ultimately
  // redirects back to the app shell (`/` by default).
  return `${BASE_URL}/api/v1/auth/oauth/${provider}/authorize`;
}

export default function LoginPage() {
  // useSearchParams() forces client-side rendering and demands a Suspense
  // boundary on Next.js 15+ — wrap the actual form so the page itself can
  // still be statically prepared.
  return (
    <Suspense fallback={<LoginPageShell />}>
      <LoginPageInner />
    </Suspense>
  );
}

function LoginPageShell() {
  const t = useTranslations("sane.login");
  return (
    <main className="flex min-h-screen items-center justify-center p-6 bg-surface-0">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle role="heading" aria-level={1} className="text-2xl">{t("title.login")}</CardTitle>
          <CardDescription>{t("loadingOptions")}</CardDescription>
        </CardHeader>
      </Card>
    </main>
  );
}

function LoginPageInner() {
  const t = useTranslations("sane");
  const router = useRouter();
  const searchParams = useSearchParams();
  const [mode, setMode] = useState<Mode>("login");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [providers, setProviders] = useState<ProvidersResponse | null>(null);
  const [providersError, setProvidersError] = useState<string | null>(null);

  const schema = credentialsSchema(t, mode);
  const login = useAuthStore((s) => s.login);
  const register = useAuthStore((s) => s.register);

  const {
    register: registerField,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<FormValues>({
    resolver: zodResolver(schema),
    defaultValues: { email: "", username: "", password: "" },
  });

  // Middleware can't tell a valid session cookie from a stale one, so it
  // no longer bounces /login. Ask the backend: an already-signed-in user
  // goes straight to the dashboard; anything else just shows the form.
  useEffect(() => {
    let cancelled = false;
    me()
      .then((user) => {
        if (cancelled) return;
        useAuthStore.setState({ user, hydrated: true, error: null });
        if (syncLocaleCookie(user.preferred_language)) router.refresh();
        router.replace("/dashboard");
      })
      .catch(() => {
        // Not signed in (or backend unreachable): stay on the form.
      });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    getProviders()
      .then((resp) => {
        if (!cancelled) setProviders(resp);
      })
      .catch((err) => {
        if (cancelled) return;
        const detail = err instanceof ApiError ? err.detail : t("common.unreachable");
        setProvidersError(detail);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const onSubmit = async (values: FormValues) => {
    setSubmitError(null);
    try {
      let user;
      if (mode === "login") {
        // A user with two-step on gets a challenge instead of a session:
        // the code comes next, on its own screen.
        const result = await login({ email: values.email, password: values.password });
        if (isTwoStepChallenge(result)) {
          router.push(TWO_STEP_PATH);
          return;
        }
        user = result;
      } else {
        user = await register(values);
      }
      // Switch the screens to the user's own language, if they chose one.
      if (syncLocaleCookie(user.preferred_language)) router.refresh();
      router.push("/dashboard");
    } catch (err) {
      setSubmitError(submitErrorMessage(t, mode, err));
    }
  };

  const [demoPending, setDemoPending] = useState(false);
  const [demoError, setDemoError] = useState<string | null>(null);

  // Demo sites only: sign in as the demo user in one click.
  const onTryDemo = async () => {
    setDemoError(null);
    setDemoPending(true);
    try {
      const user = await demoSignIn();
      useAuthStore.setState({ user, hydrated: true, error: null });
      router.push("/dashboard");
    } catch (err) {
      setDemoError(err instanceof ApiError ? err.detail : t("demo.signIn.error"));
      setDemoPending(false);
    }
  };

  const notice = noticeMessage(t, searchParams.get("notice"));

  // Pre-providers state: assume the safe default — show nothing OAuth/magic-
  // link, password visible. Once the backend responds we render the real set.
  const passwordEnabled = providers?.password ?? true;
  const magicLinkEnabled = providers?.magic_link ?? false;
  const oauthProviders = providers?.oauth ?? [];

  return (
    <main className="flex min-h-screen items-center justify-center p-6 bg-surface-0">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle role="heading" aria-level={1} className="text-2xl">
            {mode === "login" ? t("login.title.login") : t("login.title.register")}
          </CardTitle>
          <CardDescription>
            {mode === "login"
              ? t("login.description.login")
              : t("login.description.register")}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {notice ? (
            <p
              role="alert"
              className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900"
            >
              {notice}
            </p>
          ) : null}

          {providersError ? (
            <p role="alert" className="text-sm text-destructive">
              {providersError}
            </p>
          ) : null}

          <DemoSignInView
            available={Boolean(providers?.demo)}
            pending={demoPending}
            error={demoError}
            onTry={onTryDemo}
          />

          {oauthProviders.length > 0 ? (
            <div className="space-y-2">
              {oauthProviders.map((provider) => (
                <a
                  key={provider}
                  href={oauthHref(provider)}
                  className={buttonVariants({ variant: "outline" }) + " w-full"}
                >
                  {oauthLabel(t, provider)}
                </a>
              ))}
            </div>
          ) : null}

          {oauthProviders.length > 0 && (passwordEnabled || magicLinkEnabled) ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <div className="h-px flex-1 bg-border" />
              {t("login.or")}
              <div className="h-px flex-1 bg-border" />
            </div>
          ) : null}

          {magicLinkEnabled ? <MagicLinkForm router={router} /> : null}

          {passwordEnabled ? (
            <form method="post" onSubmit={handleSubmit(onSubmit)} className="space-y-4" noValidate>
              <div className="space-y-2">
                <Label htmlFor="email">{t("common.email")}</Label>
                <Input
                  id="email"
                  type="email"
                  autoComplete="email"
                  autoFocus
                  aria-invalid={errors.email ? "true" : "false"}
                  {...registerField("email")}
                />
                {errors.email ? (
                  <p className="text-sm text-destructive">{errors.email.message}</p>
                ) : null}
              </div>

              {mode === "register" ? (
                <div className="space-y-2">
                  <Label htmlFor="username">{t("common.username")}</Label>
                  <Input
                    id="username"
                    type="text"
                    autoComplete="username"
                    autoCapitalize="none"
                    spellCheck={false}
                    maxLength={USERNAME_MAX_LENGTH}
                    aria-invalid={errors.username ? "true" : "false"}
                    aria-describedby="username-help"
                    {...registerField("username")}
                  />
                  <p id="username-help" className="text-xs text-muted-foreground">
                    {t("login.usernameHelp")}
                  </p>
                  {errors.username ? (
                    <p className="text-sm text-destructive">{errors.username.message}</p>
                  ) : null}
                </div>
              ) : null}

              <div className="space-y-2">
                <Label htmlFor="password">{t("common.password")}</Label>
                <Input
                  id="password"
                  type="password"
                  autoComplete={mode === "login" ? "current-password" : "new-password"}
                  aria-invalid={errors.password ? "true" : "false"}
                  {...registerField("password")}
                />
                {errors.password ? (
                  <p className="text-sm text-destructive">{errors.password.message}</p>
                ) : null}
              </div>

              {submitError ? (
                <p role="alert" className="text-sm text-destructive">
                  {submitError}
                </p>
              ) : null}

              <Button type="submit" className="w-full" disabled={isSubmitting}>
                {isSubmitting
                  ? t("login.submit.working")
                  : mode === "login"
                    ? t("login.submit.login")
                    : t("login.submit.register")}
              </Button>

              <p className="text-sm text-muted-foreground text-center">
                {mode === "login" ? (
                  <>
                    {t("login.switch.newHere")}{" "}
                    <button
                      type="button"
                      onClick={() => setMode("register")}
                      className="underline underline-offset-4 hover:text-foreground"
                    >
                      {t("login.switch.createAccount")}
                    </button>
                  </>
                ) : (
                  <>
                    {t("login.switch.haveAccount")}{" "}
                    <button
                      type="button"
                      onClick={() => setMode("login")}
                      className="underline underline-offset-4 hover:text-foreground"
                    >
                      {t("login.switch.signIn")}
                    </button>
                  </>
                )}
              </p>
            </form>
          ) : null}

          {!passwordEnabled && !magicLinkEnabled && oauthProviders.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("login.noMethods")}</p>
          ) : null}
        </CardContent>
      </Card>
    </main>
  );
}

// Magic-link inline form. On submit, fires off the always-202 request and
// navigates to /auth/check-email regardless of the result — the visitor
// never learns whether the address has an account (FR-009 / FR-013).
function magicLinkSchema(t: T) {
  return z.object({ email: z.string().email(t("validation.email")) });
}
type MagicLinkValues = z.infer<ReturnType<typeof magicLinkSchema>>;

function MagicLinkForm({
  router,
}: {
  router: ReturnType<typeof useRouter>;
}) {
  const t = useTranslations("sane");
  const [submitting, setSubmitting] = useState(false);
  const {
    register: registerField,
    handleSubmit,
    formState: { errors },
  } = useForm<MagicLinkValues>({
    resolver: zodResolver(magicLinkSchema(t)),
    defaultValues: { email: "" },
  });

  const onSubmit = async (values: MagicLinkValues) => {
    setSubmitting(true);
    try {
      // Fire-and-forget shape: the response is intentionally neutral and
      // is the same whether or not the address can sign in. We always
      // route to the check-email page so the visitor never learns
      // anything about the address state from the UI either.
      await requestMagicLink({ email: values.email });
    } catch {
      // Even an error path here is silenced — the backend can't legally
      // distinguish failure from success without breaking FR-009.
    } finally {
      router.push("/auth/check-email");
    }
  };

  return (
    <form method="post" onSubmit={handleSubmit(onSubmit)} className="space-y-3" noValidate>
      <div className="space-y-2">
        <Label htmlFor="magic-link-email">{t("login.magicLink.label")}</Label>
        <Input
          id="magic-link-email"
          type="email"
          autoComplete="email"
          aria-invalid={errors.email ? "true" : "false"}
          {...registerField("email")}
        />
        {errors.email ? (
          <p className="text-sm text-destructive">{errors.email.message}</p>
        ) : null}
      </div>
      <Button
        type="submit"
        variant="secondary"
        className="w-full"
        disabled={submitting}
      >
        {submitting ? t("login.magicLink.sending") : t("login.magicLink.send")}
      </Button>
    </form>
  );
}
