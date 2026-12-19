// SPDX-License-Identifier: Apache-2.0
"use client";

import { useTranslations } from "next-intl";
import { useEffect, useId, useMemo, useState } from "react";
import {
  createColumnHelper,
  useTable,
  type PaginationState,
  type SortingState,
} from "@tanstack/react-table";

import { Badge } from "@tortu-ai/sane-ui/ui/badge";
import { Button } from "@tortu-ai/sane-ui/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@tortu-ai/sane-ui/ui/dialog";

import { AdminPage, AdminSection, StatusMessage } from "@/components/admin/Admin_Page";
import { ConfirmDialog } from "@/components/admin/Confirm_Dialog";
import { DataTable } from "@/components/admin/Data_Table";
import {
  adminTableFeatures,
  firstPage,
  toLimitOffset,
  toSortParams,
  type AdminTableFeatures,
} from "@/lib/admin/table";
import { useAdminDateTime } from "@/lib/admin/use-date-time";
import {
  deleteUser,
  getUser,
  listUsers,
  type AdminUser,
  type AdminUserDetail,
  type Page,
  type UserSort,
  type UserStatus,
} from "@/lib/api/admin";
import { ApiError } from "@/lib/api/client";
import { useAuthStore } from "@/lib/stores/auth";
import { userLabel } from "@/lib/users/label";

const STATUSES: readonly UserStatus[] = ["all", "active", "deleted"];
const SORTS: readonly UserSort[] = [
  "email",
  "display_name",
  "username",
  "created_at",
  "deleted_at",
  "is_sane_admin",
];
const DEFAULT_SORT = { sort: "created_at" as UserSort, order: "desc" as const };
const EMPTY: AdminUser[] = [];

const helper = createColumnHelper<AdminTableFeatures, AdminUser>();

export default function AdminUsersPage() {
  const t = useTranslations("sane.admin.users");
  return (
    <AdminPage page="users" title={t("title")} description={t("description")} printable>
      {() => <UsersTable />}
    </AdminPage>
  );
}

function UsersTable() {
  const t = useTranslations("sane.admin");
  const formatDateTime = useAdminDateTime();
  const me = useAuthStore((s) => s.user);
  const searchId = useId();
  const statusId = useId();
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState<UserStatus>("all");
  const [sorting, setSorting] = useState<SortingState>([{ id: "created_at", desc: true }]);
  const [pagination, setPagination] = useState<PaginationState>(firstPage());
  const [data, setData] = useState<Page<AdminUser> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [viewing, setViewing] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<AdminUser | null>(null);

  // Search as you type, a moment after the last key.
  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(search);
      setPagination((p) => ({ ...p, pageIndex: 0 }));
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    listUsers({ q, status, ...toSortParams(sorting, SORTS, DEFAULT_SORT), ...toLimitOffset(pagination) })
      .then((page) => {
        if (cancelled) return;
        setData(page);
        setError(null);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof ApiError ? err.detail : t("users.loadFailed"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [q, status, sorting, pagination, version, t]);

  const columns = useMemo(
    () =>
      helper.columns([
        helper.accessor("email", { header: t("common.email") }),
        helper.accessor("display_name", {
          header: t("users.name"),
          cell: (info) => info.getValue() ?? "",
        }),
        helper.accessor("username", {
          header: t("users.username"),
          cell: (info) =>
            info.row.original.username_provisional ? (
              <span className="text-muted-foreground">
                {info.getValue()} ({t("users.provisional")})
              </span>
            ) : (
              info.getValue()
            ),
        }),
        helper.accessor("is_sane_admin", {
          header: t("users.admin"),
          sortDescFirst: true,
          cell: (info) =>
            info.getValue() ? <Badge variant="secondary">{t("common.yes")}</Badge> : t("common.no"),
        }),
        helper.accessor("created_at", {
          header: t("users.created"),
          cell: (info) => formatDateTime(info.getValue()),
        }),
        helper.accessor("deleted_at", {
          header: t("users.deleted"),
          cell: (info) => formatDateTime(info.getValue()),
        }),
        helper.display({
          id: "actions",
          header: t("common.actions"),
          cell: ({ row }) => {
            const user = row.original;
            return (
              <div className="flex gap-1 print:hidden">
                <Button
                  variant="outline"
                  size="xs"
                  onClick={() => setViewing(user.id)}
                  aria-label={t("users.viewUser", { name: userLabel(user) })}
                >
                  {t("users.view")}
                </Button>
                {user.deleted_at || user.id === me?.id ? null : (
                  <Button
                    variant="outline"
                    size="xs"
                    onClick={() => setDeleting(user)}
                    aria-label={t("users.deleteUser", { name: userLabel(user) })}
                  >
                    {t("users.delete")}
                  </Button>
                )}
              </div>
            );
          },
        }),
      ]),
    [formatDateTime, me?.id, t],
  );

  const table = useTable({
    features: adminTableFeatures,
    // A first click sorts ascending, also before the rows have loaded (see lib/admin/table).
    sortDescFirst: false,
    columns,
    data: data?.items ?? EMPTY,
    rowCount: data?.total ?? 0,
    getRowId: (row) => row.id,
    state: { sorting, pagination },
    onSortingChange: (updater) => {
      setSorting(updater);
      setPagination((p) => ({ ...p, pageIndex: 0 }));
    },
    onPaginationChange: setPagination,
    manualSorting: true,
    manualPagination: true,
    enableSortingRemoval: false,
  });

  return (
    <AdminSection title={t("users.tableTitle")}>
      <div className="mb-3 flex flex-wrap items-end gap-3 print:hidden">
        <div className="min-w-56 flex-1">
          <label htmlFor={searchId} className="mb-1 block text-xs font-medium">
            {t("users.search")}
          </label>
          <input
            id={searchId}
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          />
        </div>
        <div>
          <label htmlFor={statusId} className="mb-1 block text-xs font-medium">
            {t("users.show")}
          </label>
          <select
            id={statusId}
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as UserStatus);
              setPagination((p) => ({ ...p, pageIndex: 0 }));
            }}
            className="rounded-md border border-input bg-background px-2 py-1.5 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(`users.statuses.${s}`)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <StatusMessage error={error} message={message} />
      <DataTable table={table} caption={t("users.caption")} empty={t("users.empty")} loading={loading} />

      <UserDetailDialog userId={viewing} onClose={() => setViewing(null)} />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title={t("users.confirmTitle")}
        description={deleting ? t("users.confirmBody", { name: userLabel(deleting) }) : ""}
        confirmLabel={t("users.confirm")}
        onConfirm={async () => {
          if (!deleting) return;
          await deleteUser(deleting.id);
          setMessage(t("users.deletedMessage", { name: userLabel(deleting) }));
          setVersion((v) => v + 1);
        }}
      />
    </AdminSection>
  );
}

function UserDetailDialog({ userId, onClose }: { userId: string | null; onClose: () => void }) {
  const t = useTranslations("sane");
  const formatDateTime = useAdminDateTime();
  const [detail, setDetail] = useState<AdminUserDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!userId) return;
    let cancelled = false;
    getUser(userId)
      .then((next) => {
        if (!cancelled) {
          setDetail(next);
          setError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof ApiError ? err.detail : t("admin.users.loadOneFailed"));
      });
    return () => {
      cancelled = true;
      setDetail(null);
    };
  }, [userId, t]);

  return (
    <Dialog
      open={userId !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{detail ? userLabel(detail) : t("admin.users.user")}</DialogTitle>
          <DialogDescription>{detail ? detail.email : t("common.loading")}</DialogDescription>
        </DialogHeader>
        {error ? (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        ) : null}
        {detail ? (
          <div className="space-y-3 text-xs">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt className="text-muted-foreground">{t("admin.users.username")}</dt>
              <dd>
                {detail.username}
                {detail.username_provisional ? ` (${t("admin.users.provisional")})` : null}
              </dd>
              <dt className="text-muted-foreground">{t("admin.users.admin")}</dt>
              <dd>{detail.is_sane_admin ? t("admin.common.yes") : t("admin.common.no")}</dd>
              <dt className="text-muted-foreground">{t("admin.users.created")}</dt>
              <dd>{formatDateTime(detail.created_at)}</dd>
              <dt className="text-muted-foreground">{t("admin.users.deleted")}</dt>
              <dd>{detail.deleted_at ? formatDateTime(detail.deleted_at) : t("admin.common.no")}</dd>
            </dl>
            <div>
              <h3 className="mb-1 text-sm font-medium">{t("admin.users.groups")}</h3>
              {detail.groups.length === 0 ? (
                <p className="text-muted-foreground">{t("admin.users.noGroups")}</p>
              ) : (
                <ul className="space-y-1">
                  {detail.groups.map((g) => (
                    <li key={g.id} className="flex flex-wrap gap-2 rounded-md bg-surface-2 px-2.5 py-1.5">
                      <span className="font-medium">{g.display_name || g.slug}</span>
                      <span className="text-muted-foreground">{g.role}</span>
                      <span className="text-muted-foreground">{g.status}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
