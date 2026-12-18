"use client";

import Link from "next/link";
import { useAuthStore } from "@/lib/stores/auth";
import { userShortLabel } from "@/lib/users/label";
import { useShellStore } from "@/lib/stores/Shell";
import { MODULES, DOMAIN_MAP } from "@/lib/modules/Registry";
import { MODULE_COLORS } from "@/lib/modules/Colors";

/**
 * Sane Dashboard — the meta-level launchpad.
 * Shows heterogeneous module cards for the active domain.
 * No header labels — straight to greeting + cards.
 */
export default function DashboardPage() {
  const user = useAuthStore((s) => s.user);
  const activeDomainId = useShellStore((s) => s.activeDomainId);
  const domain = DOMAIN_MAP[activeDomainId];
  const domainModuleIds = domain?.moduleIds ?? [];
  const visibleModules = MODULES.filter((m) => domainModuleIds.includes(m.id));

  const greeting = getGreeting();

  return (
    <div>
      <h1 className="mb-1 text-xl font-bold tracking-tight">
        {greeting}, {user ? userShortLabel(user) : "there"}
      </h1>
      <p className="mb-5 text-[13px] text-muted-foreground">
        Here&apos;s what&apos;s happening across your workspace.
      </p>

      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
        {visibleModules.map((mod) => {
          const colors = MODULE_COLORS[mod.id];
          return (
            <Link
              key={mod.id}
              href={`/${mod.id}`}
              className="block rounded-xl bg-card p-4 ring-1 ring-foreground/10 transition-colors hover:ring-2"
              style={{ borderLeft: `3px solid ${colors?.accent}` }}
            >
              <div className="mb-2.5 flex items-center justify-between">
                {/* --mod-<id>-text holds the hue at WCAG AA contrast in both
                    themes; the raw accent is only a fallback. */}
                <span
                  className="text-sm font-semibold"
                  style={{ color: `var(--mod-${mod.id}-text, ${colors?.accent ?? "inherit"})` }}
                >
                  {mod.name}
                </span>
              </div>
              <ModuleCardContent moduleId={mod.id} />
            </Link>
          );
        })}
      </div>
    </div>
  );
}

function ModuleCardContent({ moduleId }: { moduleId: string }) {
  // Placeholder data — will be replaced with real API calls
  const data: Record<string, { stats: { v: string; l: string }[]; items: string[] }> = {
    quarry: {
      stats: [
        { v: "1,247", l: "Items" },
        { v: "3", l: "Jobs" },
        { v: "12", l: "Pending" },
      ],
      items: ["12 items awaiting classification", "Gmail synced 3 min ago"],
    },
    content: {
      stats: [
        { v: "8", l: "Published" },
        { v: "2", l: "Drafts" },
        { v: "3.2K", l: "Views" },
      ],
      items: ["2 drafts ready to publish", "Ghost synced 1 hr ago"],
    },
    ledger: {
      stats: [
        { v: "$4.2K", l: "This month" },
        { v: "23", l: "Txns" },
        { v: "2", l: "Unreconciled" },
      ],
      items: ["2 transactions need review", "Q1 reconciled"],
    },
  };

  const d = data[moduleId];
  if (!d) return null;

  return (
    <>
      <div className="mb-2.5 flex gap-3.5">
        {d.stats.map((s) => (
          <div key={s.l} className="flex flex-col">
            <span className="text-lg font-bold">{s.v}</span>
            <span className="text-[10px] text-muted-foreground">{s.l}</span>
          </div>
        ))}
      </div>
      <div className="flex flex-col gap-1 border-t border-border/50 pt-2.5">
        {d.items.map((item) => (
          <div key={item} className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-warning" />
            {item}
          </div>
        ))}
      </div>
    </>
  );
}

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}
