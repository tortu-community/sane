// SPDX-License-Identifier: Apache-2.0
"use client";

import { useTranslations } from "next-intl";
import { useEffect, useId, useMemo, useState } from "react";
import { createColumnHelper, useTable, type PaginationState } from "@tanstack/react-table";

import { Button } from "@tortu-ai/sane-ui/ui/button";

import { AdminPage, AdminSection, StatusMessage } from "@/components/admin/Admin_Page";
import { DataTable } from "@/components/admin/Data_Table";
import { activeGroupLabel, can } from "@/lib/admin/access";
import { dayAfter, dayStart, formatDetails } from "@/lib/admin/format";
import { adminTableFeatures, firstPage, toLimitOffset, type AdminTableFeatures } from "@/lib/admin/table";
import { useAdminDateTime } from "@/lib/admin/use-date-time";
import {
  listAudit,
  listGroupAudit,
  type AdminAccess,
  type AuditEvent,
  type AuditQuery,
  type Page,
} from "@/lib/api/admin";
import { ApiError } from "@/lib/api/client";

interface Filters {
  action: string;
  actor: string;
  from: string;
  to: string;
}

const NO_FILTERS: Filters = { action: "", actor: "", from: "", to: "" };
const EMPTY: AuditEvent[] = [];
const NO_SORT: [] = [];
const helper = createColumnHelper<AdminTableFeatures, AuditEvent>();

export default function AdminAuditPage() {
  const t = useTranslations("sane.admin.audit");
  return (
    <AdminPage page="audit" title={t("title")} description={t("description")} printable>
      {(access) => <AuditLog key={access.active_group?.id ?? "none"} access={access} />}
    </AdminPage>
  );
}

/**
 * Who did it: `system` (the label for Sane itself); a user by their name
 * (display name, else username, as the API labels them); or kind
 * and id.
 */
function actorText(e: AuditEvent, system: string): string {
  if (e.actor_kind === "system") return system;
  if (e.actor_name) return e.actor_name;
  if (e.actor_email) return e.actor_email;
  return `${e.actor_kind}: ${e.actor_id ?? ""}`;
}

function AuditLog({ access }: { access: AdminAccess }) {
  const t = useTranslations("sane.admin.audit");
  const formatDateTime = useAdminDateTime();
  const groupOnly = !access.is_sane_admin;
  const group = access.active_group;
  const groupName = activeGroupLabel(access);
  // A super admin reads everything, or narrows to the active group; a group
  // admin reads only the active group's rows.
  const [scope, setScope] = useState<"all" | "group">(groupOnly ? "group" : "all");
  const [draft, setDraft] = useState<Filters>(NO_FILTERS);
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [pagination, setPagination] = useState<PaginationState>(firstPage());
  const [data, setData] = useState<Page<AuditEvent> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const ids = {
    action: useId(),
    actionHint: useId(),
    actor: useId(),
    actorHint: useId(),
    from: useId(),
    to: useId(),
    scope: useId(),
  };

  const readsGroup = scope === "group" && group !== null && (access.is_sane_admin || can(access, "audit.view"));

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const query: AuditQuery = {
      action: filters.action,
      actor: filters.actor,
      since: dayStart(filters.from),
      until: dayAfter(filters.to),
      ...toLimitOffset(pagination),
    };
    const request = readsGroup ? listGroupAudit(group!.id, query) : listAudit(query);
    request
      .then((page) => {
        if (cancelled) return;
        setData(page);
        setError(null);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof ApiError ? err.detail : t("loadFailed"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [filters, pagination, readsGroup, group, t]);

  const showGroupColumn = !readsGroup;
  const columns = useMemo(
    () =>
      helper.columns([
        helper.accessor("occurred_at", {
          header: t("when"),
          enableSorting: false,
          cell: (info) => formatDateTime(info.getValue()),
        }),
        helper.accessor("action", { header: t("action"), enableSorting: false }),
        helper.display({
          id: "actor",
          header: t("actor"),
          cell: ({ row }) => {
            const e = row.original;
            const text = actorText(e, t("system"));
            // The email stays one hover away for admins, as the account's key.
            return e.actor_email && e.actor_email !== text ? (
              <span title={e.actor_email}>{text}</span>
            ) : (
              text
            );
          },
        }),
        helper.display({
          id: "target",
          header: t("target"),
          cell: ({ row }) =>
            row.original.target_kind ? `${row.original.target_kind}: ${row.original.target_id ?? ""}` : "",
        }),
        ...(showGroupColumn
          ? [
              helper.accessor("tenant_id", {
                header: t("group"),
                enableSorting: false,
                cell: (info) => info.getValue() ?? "",
              }),
            ]
          : []),
        helper.accessor("details", {
          header: t("details"),
          enableSorting: false,
          cell: (info) => (
            <span className="block max-w-72 whitespace-normal break-words">{formatDetails(info.getValue())}</span>
          ),
        }),
      ]),
    [formatDateTime, showGroupColumn, t],
  );

  const table = useTable({
    features: adminTableFeatures,
    // A first click sorts ascending, also before the rows have loaded (see lib/admin/table).
    sortDescFirst: false,
    columns,
    data: data?.items ?? EMPTY,
    rowCount: data?.total ?? 0,
    getRowId: (row) => row.id,
    state: { sorting: NO_SORT, pagination },
    onPaginationChange: setPagination,
    manualSorting: true,
    manualPagination: true,
  });

  const apply = (e: React.FormEvent) => {
    e.preventDefault();
    setFilters(draft);
    setPagination((p) => ({ ...p, pageIndex: 0 }));
  };

  const clear = () => {
    setDraft(NO_FILTERS);
    setFilters(NO_FILTERS);
    setPagination((p) => ({ ...p, pageIndex: 0 }));
  };

  const inputClass =
    "w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring";
  const scopeLabel = readsGroup ? (groupName ?? "") : t("everywhere");

  return (
    <AdminSection title={readsGroup && groupName ? t("titleFor", { group: groupName }) : t("title")}>
      <form method="post" onSubmit={apply} aria-label={t("filters")} className="mb-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4 print:hidden">
        {!groupOnly && group ? (
          <div className="sm:col-span-2 lg:col-span-4">
            <label htmlFor={ids.scope} className="mb-1 block text-xs font-medium">
              {t("scope")}
            </label>
            <select
              id={ids.scope}
              value={scope}
              onChange={(e) => {
                setScope(e.target.value as "all" | "group");
                setPagination((p) => ({ ...p, pageIndex: 0 }));
              }}
              className="rounded-md border border-input bg-background px-2 py-1.5 text-sm text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <option value="all">{t("everywhere")}</option>
              <option value="group">{groupName}</option>
            </select>
          </div>
        ) : null}
        <div>
          <label htmlFor={ids.action} className="mb-1 block text-xs font-medium">
            {t("action")}
          </label>
          <input
            id={ids.action}
            value={draft.action}
            onChange={(e) => setDraft({ ...draft, action: e.target.value })}
            aria-describedby={ids.actionHint}
            className={inputClass}
          />
          <p id={ids.actionHint} className="mt-1 text-[11px] text-muted-foreground">
            {t("actionHint")}
          </p>
        </div>
        <div>
          <label htmlFor={ids.actor} className="mb-1 block text-xs font-medium">
            {t("actor")}
          </label>
          <input
            id={ids.actor}
            value={draft.actor}
            onChange={(e) => setDraft({ ...draft, actor: e.target.value })}
            aria-describedby={ids.actorHint}
            className={inputClass}
          />
          <p id={ids.actorHint} className="mt-1 text-[11px] text-muted-foreground">
            {t("actorHint")}
          </p>
        </div>
        <div>
          <label htmlFor={ids.from} className="mb-1 block text-xs font-medium">
            {t("from")}
          </label>
          <input
            id={ids.from}
            type="date"
            value={draft.from}
            onChange={(e) => setDraft({ ...draft, from: e.target.value })}
            className={inputClass}
          />
        </div>
        <div>
          <label htmlFor={ids.to} className="mb-1 block text-xs font-medium">
            {t("to")}
          </label>
          <input
            id={ids.to}
            type="date"
            value={draft.to}
            onChange={(e) => setDraft({ ...draft, to: e.target.value })}
            className={inputClass}
          />
        </div>
        <div className="flex gap-2 sm:col-span-2 lg:col-span-4">
          <Button type="submit">{t("apply")}</Button>
          <Button type="button" variant="outline" onClick={clear}>
            {t("clear")}
          </Button>
        </div>
      </form>
      <StatusMessage error={error} />
      <DataTable
        table={table}
        caption={t("caption", { scope: scopeLabel })}
        empty={t("empty")}
        loading={loading}
      />
    </AdminSection>
  );
}
