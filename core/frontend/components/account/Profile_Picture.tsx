"use client";

import { type ChangeEvent, useId, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { Avatar } from "@tortu-ai/sane-ui/ui/avatar";
import { Button } from "@tortu-ai/sane-ui/ui/button";
import { PICTURE_MAX_BYTES, removePicture, uploadPicture, type UserPublic } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";
import { useAuthStore } from "@/lib/stores/auth";

/** What the file picker offers; the backend decodes the bytes whatever they claim. */
const ACCEPT = "image/jpeg,image/png,image/webp,image/gif,image/avif,image/heic,image/heif";
const MAX_MB = PICTURE_MAX_BYTES / (1024 * 1024);

/**
 * The profile picture on the account page: the picture or the initials,
 * with upload, change and remove. The backend keeps a cleaned square copy
 * (no location or other photo metadata), never the file itself.
 */
export function ProfilePicture({ user }: { user: UserPublic | null }) {
  const t = useTranslations("sane.account.profile");
  const input = useRef<HTMLInputElement>(null);
  const helpId = useId();
  const [busy, setBusy] = useState<"uploading" | "removing" | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const hasPicture = Boolean(user?.picture_url);

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = ""; // picking the same file again still fires
    if (!file) return;
    setStatus(null);
    setError(null);
    if (file.size > PICTURE_MAX_BYTES) {
      setError(t("pictureTooLarge", { mb: MAX_MB }));
      return;
    }
    setBusy("uploading");
    try {
      const updated = await uploadPicture(file);
      useAuthStore.setState({ user: updated });
      setStatus(t("pictureUpdated"));
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : t("uploadFailed"));
    } finally {
      setBusy(null);
    }
  };

  const onRemove = async () => {
    setStatus(null);
    setError(null);
    setBusy("removing");
    try {
      await removePicture();
      if (user) {
        useAuthStore.setState({
          user: { ...user, picture_url: null, picture_small_url: null },
        });
      }
      setStatus(t("pictureRemoved"));
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : t("removeFailed"));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="mb-6 flex items-center gap-4">
      <Avatar
        src={user?.picture_url}
        name={user?.display_name}
        username={user?.username}
        email={user?.email}
        seed={user?.id}
        alt={t("avatarAlt")}
        size={80}
        className="ring-1 ring-foreground/10"
      />
      <div className="flex-1">
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          hidden
          onChange={(event) => void onFile(event)}
        />
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy !== null}
            aria-describedby={helpId}
            onClick={() => input.current?.click()}
          >
            {busy === "uploading"
              ? t("uploading")
              : hasPicture
                ? t("changePicture")
                : t("uploadPicture")}
          </Button>
          {hasPicture && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={busy !== null}
              onClick={() => void onRemove()}
            >
              {busy === "removing" ? t("removing") : t("removePicture")}
            </Button>
          )}
        </div>
        <p id={helpId} className="mt-2 text-xs text-muted-foreground">
          {t("pictureHelp", { mb: MAX_MB })}
        </p>
        <p className="mt-1 text-xs" role="status" aria-live="polite">
          {status}
        </p>
        {error && (
          <p className="mt-1 text-xs text-destructive" role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
