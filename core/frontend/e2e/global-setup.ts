// SPDX-License-Identifier: Apache-2.0
/**
 * Signs in once for every signed-in page in a11y.spec.ts.
 *
 * Uses only what a real install offers: the ordinary password sign-up
 * (SIGNUP_MODE is open by default), the groups and service-key APIs (so the
 * admin pages have rows to show), and the operator CLI
 * (`python -m sane_core.cli admin grant`, which needs direct database access
 * and has no HTTP route) to make the user a Sane admin so the admin-only
 * sections render. Nothing here adds a way in.
 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { request, type APIRequestContext, type APIResponse } from "@playwright/test";

import { backendDir, backendEnv, storageStatePath, webUrl } from "./env";

export const A11Y_EMAIL = "a11y-admin@example.com";
const A11Y_PASSWORD = "a11y-password-not-a-secret";
/** Asks to join the admin's group, so the admin pages have a request to show. */
const A11Y_GUEST_EMAIL = "a11y-guest@example.com";

async function ok(what: string, call: Promise<APIResponse>): Promise<APIResponse> {
  const res = await call;
  if (!res.ok()) {
    throw new Error(`a11y setup: ${what} failed (${res.status()}): ${await res.text()}`);
  }
  return res;
}

async function createGroup(api: APIRequestContext, slug: string, displayName: string) {
  const res = await ok(
    `creating group ${slug}`,
    api.post("/api/v1/groups", { data: { slug, display_name: displayName } }),
  );
  return (await res.json()) as { id: string };
}

export default async function globalSetup() {
  const api = await request.newContext({ baseURL: webUrl });
  try {
    await ok(
      "signing up",
      api.post("/api/v1/auth/register", {
        data: { email: A11Y_EMAIL, username: "a11y-admin", password: A11Y_PASSWORD },
      }),
    );

    // Two groups, one active, so the shell's group switcher renders with
    // a choice to make.
    const first = await createGroup(api, "a11y-crew", "Accessibility crew");
    await createGroup(api, "a11y-guests", "Guests");
    await ok(
      "choosing the active group",
      api.put("/api/v1/groups/active", { data: { group_id: first.id } }),
    );

    // Rows for the admin pages: a request to join, an open invite and a
    // group service key (which also puts rows in the audit log).
    const guest = await request.newContext({ baseURL: webUrl });
    try {
      await ok(
        "signing up the guest",
        guest.post("/api/v1/auth/register", {
          data: { email: A11Y_GUEST_EMAIL, username: "a11y-guest", password: A11Y_PASSWORD },
        }),
      );
      await ok(
        "asking to join",
        guest.post("/api/v1/groups/join-requests", { data: { slug: "a11y-crew" } }),
      );
    } finally {
      await guest.dispose();
    }
    await ok(
      "inviting someone",
      api.post(`/api/v1/groups/${first.id}/invites`, {
        data: { email: "a11y-invitee@example.com", role: "member" },
      }),
    );
    await ok(
      "issuing a group service key",
      api.post(`/api/v1/groups/${first.id}/service-keys`, {
        data: { name: "Accessibility sensor", permissions: ["group.view"] },
      }),
    );

    execFileSync(
      "uv",
      ["run", "python", "-m", "sane_core.cli", "admin", "grant", A11Y_EMAIL, "--force"],
      { cwd: backendDir, env: { ...process.env, ...backendEnv }, stdio: "pipe" },
    );

    fs.mkdirSync(path.dirname(storageStatePath), { recursive: true });
    await api.storageState({ path: storageStatePath });
  } finally {
    await api.dispose();
  }
}
