// SPDX-License-Identifier: Apache-2.0
/**
 * Auth API — mirrors backend/app/auth/router.py.
 *
 * Server is the source of truth for the UserPublic + ProvidersResponse
 * shapes. The login page consults `getProviders()` on every render so the
 * UI matches the backend's current configuration without any rebuilds.
 */

import { api } from "./client";

export interface UserPublic {
  id: string;
  email: string;
  created_at: string;
  is_sane_admin: boolean;
  display_name?: string | null;
  /**
   * Every account has one, unique ignoring case: Authentik's for an account
   * that signs in there, else the one the person chose, else a provisional
   * name Sane gave (`user-` and 8 hex digits).
   */
  username: string;
  /** True while the username is a provisional one: the person should choose one. */
  username_provisional?: boolean;
  /**
   * Whether the person may choose their username now (`updateProfile({ username })`):
   * only while it's provisional, and never when Authentik owns it.
   */
  username_editable?: boolean;
  /** Whether the sign-in provider (Authentik) owns the username: it changes only there. */
  username_owned_by_provider?: boolean;
  /** BCP-47 tag the user chose (`es-MX`); null means "same as my browser". */
  preferred_language?: string | null;
  /** The user's picture (512 px square); null means "show initials". */
  picture_url?: string | null;
  /** The 128 px copy, for small avatars; null without a picture. */
  picture_small_url?: string | null;
}

/** PATCH /me body: send only what changes; `null` clears a field. */
export interface ProfileUpdate {
  display_name?: string | null;
  /** A chosen username, in place of a provisional one; can't be cleared. */
  username?: string;
  preferred_language?: string | null;
}

export interface RegisterInput {
  email: string;
  username: string;
  password: string;
}

export interface LoginInput {
  email: string;
  password: string;
}

/**
 * Methods the login page should render.
 *
 * A method appears here iff its enable flag is True AND any required
 * credentials are configured on the backend. Disabled OAuth providers
 * are absent from `oauth` — the frontend treats `oauth.includes("google")`
 * as the source of truth for that button's visibility (no false-with-flag
 * pattern).
 */
export interface ProvidersResponse {
  password: boolean;
  magic_link: boolean;
  oauth: string[];
  /** Present only on a demo site (backend DEMO on): the banner's facts, and
   * the login page offers the one-click demo sign-in. */
  demo?: DemoInfo | null;
}

/** Demo-site facts from `/auth/providers` (backend `sane_core.demo.DemoInfo`). */
export interface DemoInfo {
  /** Minutes between demo data resets (from DEMO_RESET_CRON). */
  reset_every_minutes: number;
  /** When the next reset is due, ISO 8601 UTC. */
  next_reset_at: string;
}

export function register(input: RegisterInput): Promise<UserPublic> {
  return api<UserPublic>("/api/v1/auth/register", {
    method: "POST",
    body: input,
  });
}

/**
 * A sign-in that still needs its second step (the account has two-step
 * sign-in on). The session cookie is set, but it signs nobody in until
 * `verifyTwoStep` takes a code; send the person to `/login/two-step`.
 */
export interface TwoStepChallenge {
  two_step_required: true;
}

/** What password login and magic-link verify answer. */
export type SignInResult = UserPublic | TwoStepChallenge;

export function login(input: LoginInput): Promise<SignInResult> {
  return api<SignInResult>("/api/v1/auth/login", {
    method: "POST",
    body: input,
  });
}

export function logout(): Promise<void> {
  return api<void>("/api/v1/auth/logout", { method: "POST" });
}

export function me(): Promise<UserPublic> {
  return api<UserPublic>("/api/v1/auth/me");
}

export function updateProfile(input: ProfileUpdate): Promise<UserPublic> {
  return api<UserPublic>("/api/v1/auth/me", { method: "PATCH", body: input });
}

/** POST /me/password body: the current password and the new one. */
export interface PasswordChangeInput {
  current_password: string;
  new_password: string;
}

/** What a password change did. */
export interface PasswordChanged {
  /** Other sign-ins that were ended; the one that made the change stays. */
  other_sessions_ended: number;
}

/** Shortest and longest new password the backend accepts (`sane_core.auth.passwords`). */
export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 256;

/**
 * Change the signed-in user's password. Errors arrive as `ApiError` codes:
 * `wrong_password` (403, the current password isn't right),
 * `password_too_common` (422), `no_password` (409, the account signs in
 * without one) and `rate_limited` (429).
 */
export function changePassword(input: PasswordChangeInput): Promise<PasswordChanged> {
  return api<PasswordChanged>("/api/v1/auth/me/password", { method: "POST", body: input });
}

/** Shortest and longest username a person may type (`sane_core.auth.username_rules`). */
export const USERNAME_MIN_LENGTH = 3;
export const USERNAME_MAX_LENGTH = 150;

/**
 * A username a person may type: letters, digits, `.`, `_` and `-`, and not
 * the shape of a provisional one (`user-` and 8 hex digits). The backend
 * checks it too (`invalid_username`) and says whether it's free
 * (`username_taken`).
 */
export function isValidUsername(value: string): boolean {
  const name = value.trim();
  if (!/^[A-Za-z0-9._-]{3,150}$/.test(name)) return false;
  return !/^user-[0-9a-f]{8}$/i.test(name);
}

/** Largest picture the backend accepts (`MAX_UPLOAD_BYTES`), checked here too. */
export const PICTURE_MAX_BYTES = 10 * 1024 * 1024;

/**
 * Upload a profile picture. The backend decodes it, crops it square, strips
 * its metadata and keeps a WebP copy; answers the updated user.
 */
export function uploadPicture(file: Blob): Promise<UserPublic> {
  const form = new FormData();
  form.append("file", file);
  return api<UserPublic>("/api/v1/auth/me/picture", { method: "POST", body: form });
}

/** Remove the profile picture; the initials show again. */
export function removePicture(): Promise<void> {
  return api<void>("/api/v1/auth/me/picture", { method: "DELETE" });
}

export function getProviders(): Promise<ProvidersResponse> {
  return api<ProvidersResponse>("/api/v1/auth/providers");
}

/**
 * One-click "try the demo" sign-in. Exists only on a demo site (the backend
 * answers 404 otherwise); opens a session as the demo user.
 */
export function demoSignIn(): Promise<UserPublic> {
  return api<UserPublic>("/api/v1/auth/demo", { method: "POST" });
}

/**
 * Magic-link request — always 202 with a neutral body whether or not the
 * account exists, whether or not delivery succeeded, and whether or not
 * the request was rate-limit-dropped (FR-009 / FR-013).
 */
export interface MagicLinkRequestInput {
  email: string;
  next?: string;
}

export interface MagicLinkRequested {
  detail: string;
}

export function requestMagicLink(
  input: MagicLinkRequestInput,
): Promise<MagicLinkRequested> {
  return api<MagicLinkRequested>("/api/v1/auth/magic-link/request", {
    method: "POST",
    body: { email: input.email, next: input.next ?? "/" },
  });
}

/**
 * Magic-link verify — POSTs the raw token off the emailed URL. Success
 * opens a session via the standard sane_session cookie; failure is the
 * standard neutral 401.
 */
export interface MagicLinkVerifyInput {
  token: string;
}

export function verifyMagicLink(
  input: MagicLinkVerifyInput,
): Promise<SignInResult> {
  return api<SignInResult>("/api/v1/auth/magic-link/verify", {
    method: "POST",
    body: input,
  });
}

// ---------------------------------------------------------------------------
// Two-step sign-in (an authenticator app, plus recovery codes)
// ---------------------------------------------------------------------------

const TWO_STEP = "/api/v1/auth/two-step";

export interface TwoStepStatus {
  enabled: boolean;
  recovery_codes_left: number;
  /** True for a Sane super admin while admins must use two-step sign-in. */
  required: boolean;
}

export interface TwoStepEnrollment {
  /** Base32 secret to type into the authenticator app. Shown once. */
  secret: string;
  /** otpauth:// link (opens the app on a phone). */
  otpauth_uri: string;
}

export interface RecoveryCodes {
  recovery_codes: string[];
}

/** Exactly one of the two. */
export type TwoStepCodeInput = { code: string } | { recovery_code: string };

export function getTwoStepStatus(): Promise<TwoStepStatus> {
  return api<TwoStepStatus>(TWO_STEP);
}

export function startTwoStepEnrollment(): Promise<TwoStepEnrollment> {
  return api<TwoStepEnrollment>(`${TWO_STEP}/enroll`, { method: "POST" });
}

export function confirmTwoStep(code: string): Promise<RecoveryCodes> {
  return api<RecoveryCodes>(`${TWO_STEP}/enroll/confirm`, {
    method: "POST",
    body: { code },
  });
}

export function regenerateRecoveryCodes(code: string): Promise<RecoveryCodes> {
  return api<RecoveryCodes>(`${TWO_STEP}/recovery-codes`, {
    method: "POST",
    body: { code },
  });
}

export function disableTwoStep(input: TwoStepCodeInput): Promise<void> {
  return api<void>(`${TWO_STEP}/disable`, { method: "POST", body: input });
}

/** The second step of sign-in: completes a pending session. */
export function verifyTwoStep(input: TwoStepCodeInput): Promise<UserPublic> {
  return api<UserPublic>(`${TWO_STEP}/verify`, { method: "POST", body: input });
}

/**
 * "Export my data" — everything Sane and this app keep about the signed-in
 * user, from every registered source, as one JSON document. Secrets
 * (password hashes, session tokens, connection credentials, API key hashes)
 * are never in it; each source lists what it left out.
 */
export interface UserDataExport {
  format: string;
  version: number;
  exported_at: string;
  user_id: string;
  never_exported: string;
  sources: Record<
    string,
    { rows: Record<string, unknown>[]; left_out: string[]; kept_on_delete?: string }
  >;
}

export function exportMyData(): Promise<UserDataExport> {
  return api<UserDataExport>("/api/v1/auth/me/export");
}

/** What "delete my data" did: rows erased per source, and the sources kept. */
export interface DeleteMyDataResult {
  deleted: boolean;
  erased: Record<string, number>;
  kept: string[];
}

/**
 * "Delete my data" — erases the user's rows in every registered source,
 * deletes the account and ends every session. `confirm` must be the
 * account's email, typed again; anything else is a 422.
 */
export function deleteMyData(confirm: string): Promise<DeleteMyDataResult> {
  return api<DeleteMyDataResult>("/api/v1/auth/me/delete", {
    method: "POST",
    body: { confirm },
  });
}

/** File name for a downloaded export: `sane-data-YYYY-MM-DD.json`. */
export function exportFileName(exportedAt: string): string {
  return `sane-data-${exportedAt.slice(0, 10)}.json`;
}
