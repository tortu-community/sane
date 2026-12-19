"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";

import { Button } from "@tortu-ai/sane-ui/ui/button";
import { ChooseUsername } from "@/components/account/Choose_Username";
import { ShellGrid } from "@/components/shell/Shell_Grid";
import { syncLocaleCookie } from "@/lib/i18n/locale-cookie";
import { useAuthStore } from "@/lib/stores/auth";

/**
 * Authenticated shell frame shared by the (app) and (plugins) route groups.
 *
 * Middleware only checks that a session cookie exists; the backend decides
 * whether it is valid. Hydration calls /me:
 *   - a user comes back: render the shell;
 *   - 401: the store has already asked the backend to clear the stale
 *     cookie, so we replace the route with /login (no redirect loop);
 *   - any other failure (backend down, network): show a retry instead of
 *     signing the user out.
 *
 * Once the user is known, the screens switch to their own language choice
 * (the `sane_locale` cookie, then a server re-render). An account whose
 * username is still a provisional one it may replace sees only the "choose
 * a username" step until it does; one whose name Authentik owns goes on as
 * usual (Authentik sends the name at the next sign-in there).
 */
export function AuthedShell({ children }: { children: React.ReactNode }) {
  const t = useTranslations("sane.common");
  const router = useRouter();
  const hydrate = useAuthStore((s) => s.hydrate);
  const hydrated = useAuthStore((s) => s.hydrated);
  const loading = useAuthStore((s) => s.loading);
  const user = useAuthStore((s) => s.user);
  const error = useAuthStore((s) => s.error);

  useEffect(() => {
    if (!hydrated) {
      void hydrate();
    }
  }, [hydrated, hydrate]);

  useEffect(() => {
    if (hydrated && !user && !error) {
      router.replace("/login");
    }
  }, [hydrated, user, error, router]);

  const preferredLanguage = user?.preferred_language;
  useEffect(() => {
    if (user && syncLocaleCookie(preferredLanguage)) {
      router.refresh();
    }
  }, [user, preferredLanguage, router]);

  if (hydrated && !user && error) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-surface-0">
        <div className="text-sm text-muted-foreground" role="alert">
          {error}
        </div>
        <Button variant="outline" size="sm" disabled={loading} onClick={() => void hydrate()}>
          {t("tryAgain")}
        </Button>
      </div>
    );
  }

  if (!hydrated || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-surface-0">
        <div className="text-sm text-muted-foreground">{t("loading")}</div>
      </div>
    );
  }

  if (user.username_editable) {
    return <ChooseUsername />;
  }

  return <ShellGrid>{children}</ShellGrid>;
}
