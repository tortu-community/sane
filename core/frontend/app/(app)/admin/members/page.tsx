// SPDX-License-Identifier: Apache-2.0
"use client";

import { useTranslations } from "next-intl";
import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { createColumnHelper, useTable, type SortingState } from "@tanstack/react-table";

import { Button } from "@tortu-ai/sane-ui/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@tortu-ai/sane-ui/ui/dialog";

import { AdminPage, AdminSection, StatusMessage } from "@/components/admin/Admin_Page";
import { ConfirmDialog } from "@/components/admin/Confirm_Dialog";
import { DataTable } from "@/components/admin/Data_Table";
import { ShownOnce } from "@/components/admin/Shown_Once";
import { activeGroupLabel, can } from "@/lib/admin/access";
import { adminTableFeatures, firstPage, type AdminTableFeatures } from "@/lib/admin/table";
import { useAdminDateTime } from "@/lib/admin/use-date-time";
import type { AdminAccess } from "@/lib/api/admin";
import { ApiError } from "@/lib/api/client";
import {
  approveJoinRequest,
  changeMemberRole,
  createInvite,
  declineJoinRequest,
  listInvites,
  listJoinRequests,
  listMembers,
  removeMember,
  revokeInvite,
  type Invite,
  type InviteCreated,
  type JoinRequest,
  type Member,
} from "@/lib/api/groups";
import { useAuthStore } from "@/lib/stores/auth";

const memberHelper = createColumnHelper<AdminTableFeatures, Member>();
const requestHelper = createColumnHelper<AdminTableFeatures, JoinRequest>();
const inviteHelper = createColumnHelper<AdminTableFeatures, Invite>();

const selectClass =
  "rounded-md border border-input bg-background px-2 py-1 text-xs text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:opacity-50";

export default function AdminMembersPage() {
  const t = useTranslations("sane.admin.members");
  return (
    <AdminPage page="members" title={t("title")} description={t("description")} printable>
      {(access) => <MembersAdmin key={access.active_group?.id} access={access} />}
    </AdminPage>
  );
}

function MembersAdmin({ access }: { access: AdminAccess }) {
  const t = useTranslations("sane.admin");
  const group = access.active_group!; // AdminPage only renders this with a group
  const groupName = activeGroupLabel(access) ?? group.slug;
  const canManage = can(access, "members.manage");
  const canInvite = can(access, "members.invite");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  const report = useCallback(
    async (work: () => Promise<unknown>, done: string) => {
      setError(null);
      try {
        await work();
        setMessage(done);
        refresh();
      } catch (err) {
        setError(err instanceof ApiError ? err.detail : t("common.failed"));
      }
    },
    [refresh, t],
  );

  return (
    <div className="space-y-5">
      <p className="text-sm">
        {t.rich("members.group", {
          group: groupName,
          name: (chunks) => <span className="font-medium">{chunks}</span>,
        })}
      </p>
      <StatusMessage error={error} message={message} />
      <MembersTable
        groupId={group.id}
        groupName={groupName}
        roles={access.roles}
        canManage={canManage}
        version={version}
        report={report}
      />
      {canManage ? (
        <JoinRequestsTable groupId={group.id} roles={access.roles} version={version} report={report} />
      ) : null}
      {canInvite ? (
        <InvitesTable groupId={group.id} roles={access.roles} version={version} report={report} refresh={refresh} />
      ) : null}
    </div>
  );
}

type Report = (work: () => Promise<unknown>, done: string) => Promise<void>;

function useList<T>(load: () => Promise<T[]>, version: number) {
  const t = useTranslations("sane.admin.members");
  const [rows, setRows] = useState<T[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    load()
      .then((next) => {
        if (!cancelled) {
          setRows(next);
          setError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof ApiError ? err.detail : t("loadFailed"));
      });
    return () => {
      cancelled = true;
    };
  }, [load, version, t]);
  return { rows, error };
}

function MembersTable({
  groupId,
  groupName,
  roles,
  canManage,
  version,
  report,
}: {
  groupId: string;
  groupName: string;
  roles: string[];
  canManage: boolean;
  version: number;
  report: Report;
}) {
  const t = useTranslations("sane.admin");
  const formatDateTime = useAdminDateTime();
  const me = useAuthStore((s) => s.user);
  const load = useCallback(() => listMembers(groupId), [groupId]);
  const { rows, error } = useList(load, version);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [sorting, setSorting] = useState<SortingState>([{ id: "name", desc: false }]);
  const [pagination, setPagination] = useState(firstPage());

  const columns = useMemo(
    () =>
      memberHelper.columns([
        memberHelper.accessor("name", { header: t("members.name"), sortFn: "text" }),
        memberHelper.accessor("email", { header: t("common.email"), sortFn: "text" }),
        memberHelper.accessor("role", {
          header: t("common.role"),
          sortFn: "text",
          cell: ({ row }) => {
            const m = row.original;
            if (!canManage) return m.role;
            return (
              <>
                <span className="hidden print:inline">{m.role}</span>
                <select
                  aria-label={t("members.roleFor", { name: m.name })}
                  value={m.role}
                  onChange={(e) => {
                    const role = e.target.value;
                    void report(
                      () => changeMemberRole(groupId, m.user_id, role),
                      t("members.roleChanged", { name: m.name, role }),
                    );
                  }}
                  className={`${selectClass} print:hidden`}
                >
                  {(roles.includes(m.role) ? roles : [m.role, ...roles]).map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </>
            );
          },
        }),
        memberHelper.accessor("joined_at", {
          header: t("members.joined"),
          sortFn: "datetime",
          cell: (info) => formatDateTime(info.getValue()),
        }),
        ...(canManage
          ? [
              memberHelper.display({
                id: "actions",
                header: t("common.actions"),
                cell: ({ row }) =>
                  row.original.user_id === me?.id ? null : (
                    <Button
                      variant="outline"
                      size="xs"
                      className="print:hidden"
                      onClick={() => setRemoving(row.original)}
                      aria-label={t("members.removeMember", { name: row.original.name })}
                    >
                      {t("members.remove")}
                    </Button>
                  ),
              }),
            ]
          : []),
      ]),
    [canManage, formatDateTime, groupId, me?.id, report, roles, t],
  );

  const table = useTable({
    features: adminTableFeatures,
    // A first click sorts ascending, also before the rows have loaded (see lib/admin/table).
    sortDescFirst: false,
    columns,
    data: rows ?? EMPTY_MEMBERS,
    getRowId: (row) => row.user_id,
    state: { sorting, pagination },
    onSortingChange: setSorting,
    onPaginationChange: setPagination,
    enableSortingRemoval: false,
  });

  return (
    <AdminSection title={t("members.members")}>
      {error ? (
        <p role="alert" className="mb-2 text-xs text-destructive">
          {error}
        </p>
      ) : null}
      <DataTable
        table={table}
        caption={t("members.membersCaption", { group: groupName })}
        empty={t("members.noMembers")}
        loading={rows === null && !error}
      />
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => {
          if (!open) setRemoving(null);
        }}
        title={t("members.confirmRemove")}
        description={
          removing ? t("members.confirmRemoveBody", { name: removing.name, group: groupName }) : ""
        }
        confirmLabel={t("members.remove")}
        onConfirm={async () => {
          if (!removing) return;
          await removeMember(groupId, removing.user_id);
          await report(async () => {}, t("members.removed", { name: removing.name }));
        }}
      />
    </AdminSection>
  );
}

const EMPTY_MEMBERS: Member[] = [];
const EMPTY_REQUESTS: JoinRequest[] = [];
const EMPTY_INVITES: Invite[] = [];

function JoinRequestsTable({
  groupId,
  roles,
  version,
  report,
}: {
  groupId: string;
  roles: string[];
  version: number;
  report: Report;
}) {
  const t = useTranslations("sane.admin");
  const formatDateTime = useAdminDateTime();
  const load = useCallback(() => listJoinRequests(groupId), [groupId]);
  const { rows, error } = useList(load, version);
  const [sorting, setSorting] = useState<SortingState>([{ id: "requested_at", desc: false }]);
  const [pagination, setPagination] = useState(firstPage());
  const [chosen, setChosen] = useState<Record<string, string>>({});

  const columns = useMemo(
    () =>
      requestHelper.columns([
        requestHelper.accessor("name", { header: t("members.name"), sortFn: "text" }),
        requestHelper.accessor("email", { header: t("common.email"), sortFn: "text" }),
        requestHelper.accessor("requested_at", {
          header: t("members.requested"),
          sortFn: "datetime",
          cell: (info) => formatDateTime(info.getValue()),
        }),
        requestHelper.display({
          id: "role",
          header: t("common.role"),
          cell: ({ row }) => (
            <select
              aria-label={t("members.roleFor", { name: row.original.name })}
              value={chosen[row.original.user_id] ?? "member"}
              onChange={(e) =>
                setChosen((c) => ({ ...c, [row.original.user_id]: e.target.value }))
              }
              className={selectClass}
            >
              {roles.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          ),
        }),
        requestHelper.display({
          id: "actions",
          header: t("common.actions"),
          cell: ({ row }) => {
            const r = row.original;
            const role = chosen[r.user_id] ?? "member";
            return (
              <div className="flex gap-1">
                <Button
                  size="xs"
                  onClick={() =>
                    void report(
                      () => approveJoinRequest(groupId, r.user_id, role),
                      t("members.approved", { name: r.name }),
                    )
                  }
                  aria-label={t("members.approveRequest", { name: r.name })}
                >
                  {t("members.approve")}
                </Button>
                <Button
                  variant="outline"
                  size="xs"
                  onClick={() =>
                    void report(
                      () => declineJoinRequest(groupId, r.user_id),
                      t("members.declined", { name: r.name }),
                    )
                  }
                  aria-label={t("members.declineRequest", { name: r.name })}
                >
                  {t("members.decline")}
                </Button>
              </div>
            );
          },
        }),
      ]),
    [chosen, formatDateTime, groupId, report, roles, t],
  );

  const table = useTable({
    features: adminTableFeatures,
    // A first click sorts ascending, also before the rows have loaded (see lib/admin/table).
    sortDescFirst: false,
    columns,
    data: rows ?? EMPTY_REQUESTS,
    getRowId: (row) => row.user_id,
    state: { sorting, pagination },
    onSortingChange: setSorting,
    onPaginationChange: setPagination,
    enableSortingRemoval: false,
  });

  return (
    <AdminSection title={t("members.requests")} className="print:hidden">
      {error ? (
        <p role="alert" className="mb-2 text-xs text-destructive">
          {error}
        </p>
      ) : null}
      <DataTable
        table={table}
        caption={t("members.requests")}
        empty={t("members.noRequests")}
        loading={rows === null && !error}
        hidePaging={(rows?.length ?? 0) <= 10}
      />
    </AdminSection>
  );
}

function InvitesTable({
  groupId,
  roles,
  version,
  report,
  refresh,
}: {
  groupId: string;
  roles: string[];
  version: number;
  report: Report;
  refresh: () => void;
}) {
  const t = useTranslations("sane.admin");
  const formatDateTime = useAdminDateTime();
  const load = useCallback(() => listInvites(groupId), [groupId]);
  const { rows, error } = useList(load, version);
  const [sorting, setSorting] = useState<SortingState>([{ id: "created_at", desc: true }]);
  const [pagination, setPagination] = useState(firstPage());
  const [revoking, setRevoking] = useState<Invite | null>(null);
  const [created, setCreated] = useState<InviteCreated | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [sending, setSending] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const emailId = useId();
  const roleId = useId();
  const formErrorId = useId();

  const columns = useMemo(
    () =>
      inviteHelper.columns([
        inviteHelper.accessor("email", { header: t("common.email"), sortFn: "text" }),
        inviteHelper.accessor("role", { header: t("common.role"), sortFn: "text" }),
        inviteHelper.accessor("created_at", {
          header: t("members.sent"),
          sortFn: "datetime",
          cell: (info) => formatDateTime(info.getValue()),
        }),
        inviteHelper.accessor("expires_at", {
          header: t("members.expires"),
          sortFn: "datetime",
          cell: (info) => formatDateTime(info.getValue()),
        }),
        inviteHelper.display({
          id: "actions",
          header: t("common.actions"),
          cell: ({ row }) => (
            <Button
              variant="outline"
              size="xs"
              onClick={() => setRevoking(row.original)}
              aria-label={t("members.revokeInvite", { email: row.original.email })}
            >
              {t("members.revoke")}
            </Button>
          ),
        }),
      ]),
    [formatDateTime, t],
  );

  const table = useTable({
    features: adminTableFeatures,
    // A first click sorts ascending, also before the rows have loaded (see lib/admin/table).
    sortDescFirst: false,
    columns,
    data: rows ?? EMPTY_INVITES,
    getRowId: (row) => row.id,
    state: { sorting, pagination },
    onSortingChange: setSorting,
    onPaginationChange: setPagination,
    enableSortingRemoval: false,
  });

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    setSending(true);
    setFormError(null);
    try {
      const invite = await createInvite(groupId, { email: email.trim(), role });
      setCreated(invite);
      setEmail("");
      refresh();
    } catch (err) {
      setFormError(err instanceof ApiError ? err.detail : t("members.inviteFailed"));
    } finally {
      setSending(false);
    }
  };

  return (
    <AdminSection title={t("members.invites")} className="print:hidden">
      <form method="post" onSubmit={(e) => void send(e)} className="mb-3 flex flex-wrap items-end gap-3" noValidate>
        <div className="min-w-56 flex-1">
          <label htmlFor={emailId} className="mb-1 block text-xs font-medium">
            {t("members.inviteEmail")}
          </label>
          <input
            id={emailId}
            type="email"
            required
            autoComplete="off"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            aria-invalid={formError ? true : undefined}
            aria-describedby={formError ? formErrorId : undefined}
            className="w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          />
        </div>
        <div>
          <label htmlFor={roleId} className="mb-1 block text-xs font-medium">
            {t("common.role")}
          </label>
          <select
            id={roleId}
            value={role}
            onChange={(e) => setRole(e.target.value)}
            className={`${selectClass} py-1.5 text-sm`}
          >
            {roles.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </div>
        <Button type="submit" disabled={sending || email.trim() === ""}>
          {t("members.sendInvite")}
        </Button>
      </form>
      {formError ? (
        <p id={formErrorId} role="alert" className="mb-2 text-xs text-destructive">
          {formError}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mb-2 text-xs text-destructive">
          {error}
        </p>
      ) : null}
      <DataTable
        table={table}
        caption={t("members.invitesCaption")}
        empty={t("members.noInvites")}
        loading={rows === null && !error}
        hidePaging={(rows?.length ?? 0) <= 10}
      />

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => {
          if (!open) setRevoking(null);
        }}
        title={t("members.confirmRevoke")}
        description={revoking ? t("members.confirmRevokeBody", { email: revoking.email }) : ""}
        confirmLabel={t("members.revoke")}
        onConfirm={async () => {
          if (!revoking) return;
          await revokeInvite(groupId, revoking.id);
          await report(async () => {}, t("members.revoked", { email: revoking.email }));
        }}
      />

      <Dialog
        open={created !== null}
        onOpenChange={(open) => {
          if (!open) setCreated(null);
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{t("members.inviteSentTitle")}</DialogTitle>
            <DialogDescription>
              {created
                ? created.email_sent
                  ? t("members.inviteEmailed", { email: created.email })
                  : t("members.inviteNotEmailed", { email: created.email })
                : ""}
            </DialogDescription>
          </DialogHeader>
          {created ? (
            <ShownOnce
              label={t("members.inviteLink")}
              value={created.accept_url}
              warning={t("members.inviteWarning")}
            />
          ) : null}
          <DialogFooter>
            <Button onClick={() => setCreated(null)}>{t("common.done")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </AdminSection>
  );
}
