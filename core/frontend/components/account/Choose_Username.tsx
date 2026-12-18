// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";

import { Button } from "@tortu-ai/sane-ui/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@tortu-ai/sane-ui/ui/card";
import { Input } from "@tortu-ai/sane-ui/ui/input";
import { Label } from "@tortu-ai/sane-ui/ui/label";
import { isValidUsername, updateProfile, USERNAME_MAX_LENGTH } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";
import { signOut } from "@/lib/auth/sign-out";
import { useAuthStore } from "@/lib/stores/auth";

/**
 * The one required step before the console: choose a username.
 *
 * Shown by the authed shell in place of every screen while the account's
 * username is a provisional one it may replace (`username_editable`: it came
 * in through Google, Microsoft, an email link or an app, and Authentik doesn't
 * own it). Saving sets the name and clears the flag, and the shell renders
 * as usual. The person can sign out instead; the step is back at their next
 * sign-in.
 */
export function ChooseUsername() {
  const t = useTranslations("sane");
  const router = useRouter();
  const logout = useAuthStore((s) => s.logout);
  const inputId = useId();
  const helpId = useId();
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const onSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const name = value.trim();
    if (!isValidUsername(name)) {
      setError(t("validation.username"));
      return;
    }
    setError(null);
    setSaving(true);
    try {
      const user = await updateProfile({ username: name });
      useAuthStore.setState({ user });
    } catch (err) {
      // A taken or refused name: the server's message is already translated.
      setError(err instanceof ApiError ? err.detail : t("chooseUsername.failed"));
      setSaving(false);
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-surface-0 p-6">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle role="heading" aria-level={1} className="text-2xl">
            {t("chooseUsername.title")}
          </CardTitle>
          <CardDescription>{t("chooseUsername.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form method="post" onSubmit={onSubmit} className="space-y-4" noValidate>
            <div className="space-y-2">
              <Label htmlFor={inputId}>{t("common.username")}</Label>
              <Input
                id={inputId}
                type="text"
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                autoFocus
                maxLength={USERNAME_MAX_LENGTH}
                aria-invalid={error ? "true" : "false"}
                aria-describedby={helpId}
                value={value}
                onChange={(event) => setValue(event.target.value)}
              />
              <p id={helpId} className="text-xs text-muted-foreground">
                {t("chooseUsername.help")}
              </p>
              {error ? (
                <p role="alert" className="text-sm text-destructive">
                  {error}
                </p>
              ) : null}
            </div>
            <Button type="submit" className="w-full" disabled={saving}>
              {saving ? t("chooseUsername.working") : t("chooseUsername.submit")}
            </Button>
            <Button
              type="button"
              variant="ghost"
              className="w-full"
              disabled={saving}
              onClick={() => void signOut(logout, (href) => router.replace(href))}
            >
              {t("chooseUsername.signOut")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
