// SPDX-License-Identifier: Apache-2.0
/**
 * What the screens call a person, the same rule as the backend's
 * `sane_core.users.names.user_label`: their display name; without one, their
 * username. Every account has a username, so the email only shows as a
 * safety net. Lists the API already labels (members, join requests, the
 * audit log) send it as `name` / `actor_name`; use this for the rest.
 */

export interface Labelled {
  email: string;
  display_name?: string | null;
  username?: string | null;
}

/** The person's label: display name, else username (else email, as a safety net). */
export function userLabel(user: Labelled): string {
  return user.display_name?.trim() || user.username?.trim() || user.email;
}

/** Like {@link userLabel}, but an email gives only its part before the `@` (for greetings). */
export function userShortLabel(user: Labelled): string {
  return user.display_name?.trim() || user.username?.trim() || user.email.split("@")[0] || user.email;
}
