// SPDX-License-Identifier: Apache-2.0
/**
 * Groups API — mirrors sane_core/tenancy/router.py (`/api/v1/groups`).
 *
 * The caller's groups and the session's active group (the shell's group
 * switcher), and a group's members, invites and join requests (the admin
 * members page).
 */

import { api } from "./client";

export interface GroupSummary {
  id: string;
  slug: string;
  display_name: string | null;
  /** The caller's role there; null for a Sane admin who isn't a member. */
  role: string | null;
}

export interface MyGroups {
  active_group_id: string | null;
  groups: GroupSummary[];
}

/** The groups the caller is an approved member of, and the active one. */
export function listMyGroups(): Promise<MyGroups> {
  return api<MyGroups>("/api/v1/groups");
}

/** Make `groupId` this sign-in's active group (`null` clears it). */
export function setActiveGroup(groupId: string | null): Promise<MyGroups> {
  return api<MyGroups>("/api/v1/groups/active", {
    method: "PUT",
    body: { group_id: groupId },
  });
}

/** The name to show for a group: its display name, else its handle. */
export function groupLabel(group: GroupSummary): string {
  return group.display_name?.trim() || group.slug;
}

// -- members, invites and join requests (group admins) ------------------------

export interface Member {
  user_id: string;
  email: string;
  /** How to show them: display name, else username. */
  name: string;
  username: string;
  role: string;
  status: string;
  joined_at: string;
}

export interface Invite {
  id: string;
  email: string;
  role: string;
  expires_at: string;
  created_at: string;
}

export interface InviteCreated extends Invite {
  /** The accept link, shown once. It only works for the invited email. */
  accept_url: string;
  email_sent: boolean;
}

export interface JoinRequest {
  user_id: string;
  email: string;
  /** How to show them: display name, else username. */
  name: string;
  username: string;
  requested_at: string;
}

const groupPath = (groupId: string) => `/api/v1/groups/${encodeURIComponent(groupId)}`;
const userPath = (userId: string) => encodeURIComponent(userId);

export function listMembers(groupId: string): Promise<Member[]> {
  return api<Member[]>(`${groupPath(groupId)}/members`);
}

export function changeMemberRole(groupId: string, userId: string, role: string): Promise<Member> {
  return api<Member>(`${groupPath(groupId)}/members/${userPath(userId)}`, {
    method: "PATCH",
    body: { role },
  });
}

export function removeMember(groupId: string, userId: string): Promise<void> {
  return api<void>(`${groupPath(groupId)}/members/${userPath(userId)}`, { method: "DELETE" });
}

export function listInvites(groupId: string): Promise<Invite[]> {
  return api<Invite[]>(`${groupPath(groupId)}/invites`);
}

export function createInvite(
  groupId: string,
  input: { email: string; role: string },
): Promise<InviteCreated> {
  return api<InviteCreated>(`${groupPath(groupId)}/invites`, { method: "POST", body: input });
}

export function revokeInvite(groupId: string, inviteId: string): Promise<void> {
  return api<void>(`${groupPath(groupId)}/invites/${encodeURIComponent(inviteId)}`, {
    method: "DELETE",
  });
}

export function listJoinRequests(groupId: string): Promise<JoinRequest[]> {
  return api<JoinRequest[]>(`${groupPath(groupId)}/join-requests`);
}

export function approveJoinRequest(groupId: string, userId: string, role: string): Promise<Member> {
  return api<Member>(`${groupPath(groupId)}/join-requests/${userPath(userId)}/approve`, {
    method: "POST",
    body: { role },
  });
}

export function declineJoinRequest(groupId: string, userId: string): Promise<void> {
  return api<void>(`${groupPath(groupId)}/join-requests/${userPath(userId)}/decline`, {
    method: "POST",
  });
}
