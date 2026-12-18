// SPDX-License-Identifier: Apache-2.0
/**
 * Admin API — mirrors sane_core/admin (`/api/v1/admin` and a group's
 * `/api/v1/groups/{id}/audit` and `/service-keys`).
 *
 * Lists are paged on the server and answer `{items, total, limit, offset}`.
 */

import { api } from "./client";

export interface Page<T> {
  items: T[];
  /** Rows matching the filters, before paging. */
  total: number;
  limit: number;
  offset: number;
}

export interface PageRequest {
  limit: number;
  offset: number;
}

/** Builds `?a=1&b=2` from the set values only (no empty strings or nulls). */
export function toQuery(params: Record<string, string | number | null | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined) continue;
    const text = String(value).trim();
    if (text !== "") query.set(key, text);
  }
  const out = query.toString();
  return out ? `?${out}` : "";
}

// -- what the caller may open ---------------------------------------------------

export interface AdminAccess {
  is_sane_admin: boolean;
  active_group: {
    id: string;
    slug: string;
    display_name: string | null;
    role: string | null;
  } | null;
  /** Permissions held in the active group. */
  group_permissions: string[];
  /** Every registered permission (super admins only). */
  registered_permissions: string[];
  /** Roles a member can be given. */
  roles: string[];
}

export function getAdminAccess(): Promise<AdminAccess> {
  return api<AdminAccess>("/api/v1/admin/access");
}

// -- users ------------------------------------------------------------------------

export interface AdminUser {
  id: string;
  email: string;
  display_name: string | null;
  /** Unique ignoring case: Authentik's, chosen by the person, or provisional. */
  username: string;
  /** A provisional name (`user-` and 8 hex digits) the person hasn't replaced yet. */
  username_provisional: boolean;
  is_sane_admin: boolean;
  created_at: string;
  deleted_at: string | null;
}

export interface AdminUserGroup {
  id: string;
  slug: string;
  display_name: string | null;
  role: string;
  status: string;
  since: string;
}

export interface AdminUserDetail extends AdminUser {
  groups: AdminUserGroup[];
}

export type UserSort =
  | "email"
  | "display_name"
  | "username"
  | "created_at"
  | "deleted_at"
  | "is_sane_admin";
export type UserStatus = "all" | "active" | "deleted";

export interface UserQuery extends PageRequest {
  q?: string;
  status?: UserStatus;
  sort?: UserSort;
  order?: "asc" | "desc";
}

export function listUsers(query: UserQuery): Promise<Page<AdminUser>> {
  return api<Page<AdminUser>>(`/api/v1/admin/users${toQuery({ ...query })}`);
}

export function getUser(userId: string): Promise<AdminUserDetail> {
  return api<AdminUserDetail>(`/api/v1/admin/users/${encodeURIComponent(userId)}`);
}

/** Soft-deletes the user: sessions end, open invites are revoked, rows are kept. */
export function deleteUser(userId: string): Promise<AdminUser> {
  return api<AdminUser>(`/api/v1/admin/users/${encodeURIComponent(userId)}`, {
    method: "DELETE",
  });
}

// -- audit log ------------------------------------------------------------------

export interface AuditEvent {
  id: string;
  occurred_at: string;
  actor_kind: string;
  actor_id: string | null;
  actor_email: string | null;
  /** How to show a user actor: display name, else username. */
  actor_name?: string | null;
  acting_as_kind: string | null;
  acting_as_id: string | null;
  tenant_id: string | null;
  action: string;
  target_kind: string | null;
  target_id: string | null;
  request_id: string | null;
  details: Record<string, unknown> | null;
}

export interface AuditQuery extends PageRequest {
  /** Exact action, or a prefix ending in a dot (`membership.`). */
  action?: string;
  /** An actor id, a user's email or a username. */
  actor?: string;
  /** ISO time, inclusive. */
  since?: string;
  /** ISO time, exclusive. */
  until?: string;
}

/** Every audit row (super admins); `groupId` limits it to one group. */
export function listAudit(query: AuditQuery & { group_id?: string }): Promise<Page<AuditEvent>> {
  return api<Page<AuditEvent>>(`/api/v1/admin/audit${toQuery({ ...query })}`);
}

/** One group's audit rows (needs `audit.view` there). */
export function listGroupAudit(groupId: string, query: AuditQuery): Promise<Page<AuditEvent>> {
  return api<Page<AuditEvent>>(
    `/api/v1/groups/${encodeURIComponent(groupId)}/audit${toQuery({ ...query })}`,
  );
}

// -- service keys ---------------------------------------------------------------

export interface ServiceKey {
  id: string;
  name: string;
  owner_kind: "app" | "group";
  owner_id: string;
  prefix: string;
  permissions: string[];
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  status: "active" | "revoked" | "expired";
}

export interface IssuedServiceKey extends ServiceKey {
  /** The whole key. Shown once; only its hash is stored. */
  key: string;
}

export interface ServiceKeyInput {
  name: string;
  permissions: string[];
  /** ISO time in the future, or null for no expiry. */
  expires_at: string | null;
}

/** Whose keys a keys page manages: the app's (super admins) or one group's. */
export type KeyScope = { kind: "app" } | { kind: "group"; groupId: string };

function keysPath(scope: KeyScope): string {
  return scope.kind === "app"
    ? "/api/v1/admin/service-keys"
    : `/api/v1/groups/${encodeURIComponent(scope.groupId)}/service-keys`;
}

export function listServiceKeys(scope: KeyScope, page: PageRequest): Promise<Page<ServiceKey>> {
  return api<Page<ServiceKey>>(`${keysPath(scope)}${toQuery({ ...page })}`);
}

export function issueServiceKey(
  scope: KeyScope,
  input: ServiceKeyInput & { app_id?: string },
): Promise<IssuedServiceKey> {
  return api<IssuedServiceKey>(keysPath(scope), { method: "POST", body: input });
}

export function revokeServiceKey(scope: KeyScope, keyId: string): Promise<ServiceKey> {
  return api<ServiceKey>(`${keysPath(scope)}/${encodeURIComponent(keyId)}/revoke`, {
    method: "POST",
  });
}

// -- plugin switches ---------------------------------------------------------------

/** One plugin on the admin plugins page (`GET /api/v1/admin/plugins`). */
export interface AdminPlugin {
  id: string;
  name: string;
  version: string;
  description: string;
  distribution: string;
  /** What happened at boot: loaded, failed, skipped or incompatible. */
  state: string;
  reason: string | null;
  /** False for sane-core's built-ins and for plugins the deploy turned off or didn't pin. */
  switchable: boolean;
  /** The switch: whether the plugin should run. */
  on: boolean;
  /** Whether the server imported the plugin's code when it started. */
  code_loaded: boolean;
  /** The switch and the loaded code disagree until the server restarts. */
  restart_required: boolean;
  changed_at: string | null;
  changed_by: string | null;
}

export interface AdminPlugins {
  items: AdminPlugin[];
  /** Whether this install lets an admin restart the server from here. */
  restart_enabled: boolean;
}

export function listPluginSwitches(): Promise<AdminPlugins> {
  return api<AdminPlugins>("/api/v1/admin/plugins");
}

/** Switch a plugin on or off. Its data is kept either way. */
export function setPluginSwitch(pluginId: string, on: boolean): Promise<AdminPlugin> {
  return api<AdminPlugin>(`/api/v1/admin/plugins/${encodeURIComponent(pluginId)}`, {
    method: "PUT",
    body: { on },
  });
}

/** Restart the server so switched plugins load or unload (202, then it restarts). */
export function restartServer(): Promise<{ restarting: boolean }> {
  return api<{ restarting: boolean }>("/api/v1/admin/restart", { method: "POST" });
}
