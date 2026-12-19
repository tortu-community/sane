"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { useTranslations } from "next-intl";
import { AdminLinkList } from "@/components/admin/Admin_Links";
import { adminLinks, type AdminLink } from "@/lib/admin/access";
import { useAdminAccess } from "@/lib/admin/use-admin-access";
import { MODULES, DOMAINS } from "@/lib/modules/Registry";
import { useAuthStore } from "@/lib/stores/auth";
import { ApiError } from "@/lib/api/client";
import { Switch } from "@tortu-ai/sane-ui/ui/switch";
import { useDateTime } from "@/lib/i18n/format";
import {
  createAutomationToken,
  getDevConfig,
  setDevConfig,
  type DevConfig,
} from "@/lib/api/dev";

/**
 * Settings (Sane) — platform administration.
 * Accessible via the gear icon in the footer.
 */
export default function SettingsPage() {
  const t = useTranslations("sane.settings");
  const [section, setSection] = useState("modules");
  const user = useAuthStore((s) => s.user);
  const isAdmin = user?.is_sane_admin ?? false;
  // The admin pages this person may open (super admin, or group admin of the
  // active group); the section is hidden when there are none.
  const { access } = useAdminAccess();
  const admin = adminLinks(access);

  const sections = [
    { id: "modules", label: t("sections.modules") },
    { id: "connections", label: t("sections.connections") },
    { id: "domains", label: t("sections.domains") },
    { id: "appearance", label: t("sections.appearance") },
    { id: "security", label: t("sections.security") },
    { id: "system", label: t("sections.system") },
    ...(admin.length > 0 ? [{ id: "administration", label: t("sections.administration") }] : []),
    ...(isAdmin ? [{ id: "dev-tools", label: t("sections.devTools") }] : []),
  ];

  return (
    <div className="mx-auto grid max-w-4xl grid-cols-[180px_1fr] gap-5">
      {/* The shell's toolbar shows "Settings" visually; this names the page
          for screen readers and anchors the h2 panel headings below. */}
      <h1 className="sr-only">{t("title")}</h1>
      {/* Section nav */}
      <nav className="flex flex-col gap-0.5" aria-label={t("nav")}>
        {sections.map((s) => (
          <button
            key={s.id}
            type="button"
            onClick={() => setSection(s.id)}
            aria-current={section === s.id ? "true" : undefined}
            className={`rounded-md px-2.5 py-1.5 text-left text-xs transition-colors ${
              section === s.id
                ? "bg-surface-1 font-medium text-primary"
                : "text-muted-foreground hover:bg-surface-1 hover:text-foreground"
            }`}
          >
            {s.label}
          </button>
        ))}
      </nav>

      {/* Content */}
      <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10">
        {section === "modules" && <ModulesPanel />}
        {section === "connections" && <ConnectionsPanel />}
        {section === "domains" && <DomainsPanel />}
        {section === "appearance" && <AppearancePanel />}
        {section === "security" && <SecurityPanel />}
        {section === "system" && <SystemPanel />}
        {section === "administration" && admin.length > 0 && (
          <AdministrationPanel links={admin} />
        )}
        {section === "dev-tools" && isAdmin && <DeveloperToolsPanel />}
      </div>
    </div>
  );
}

function ModulesPanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.modules")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("modules.subtitle")}</p>
      {MODULES.map((m) => (
        <div
          key={m.id}
          className="flex items-center justify-between border-b border-border/50 py-2 last:border-0"
        >
          <div>
            <div className="text-xs font-medium">{m.name}</div>
          </div>
          <div className="h-[18px] w-8 rounded-full bg-primary relative cursor-pointer">
            <div className="absolute top-[2px] left-[16px] h-[14px] w-[14px] rounded-full bg-foreground" />
          </div>
        </div>
      ))}
    </div>
  );
}

function ConnectionsPanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.connections")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("connections.subtitle")}</p>
      <p className="text-xs text-muted-foreground italic">{t("connections.soon")}</p>
    </div>
  );
}

function DomainsPanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.domains")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("domains.subtitle")}</p>
      {DOMAINS.map((d) => (
        <div
          key={d.id}
          className="mb-1.5 flex items-center justify-between rounded-md bg-surface-2 px-3 py-2"
        >
          <div>
            <div className="text-xs font-medium">{d.label}</div>
            <div className="text-[11px] text-muted-foreground">
              {t("domains.modules", { list: d.moduleIds.join(", ") })}
            </div>
          </div>
          <div
            className="h-5 w-5 rounded border border-border"
            style={{ background: d.color }}
          />
        </div>
      ))}
    </div>
  );
}

function AppearancePanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.appearance")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("appearance.subtitle")}</p>
      <p className="text-xs text-muted-foreground italic">{t("appearance.soon")}</p>
    </div>
  );
}

function SecurityPanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.security")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("security.subtitle")}</p>
      <p className="text-xs text-muted-foreground italic">{t("security.soon")}</p>
    </div>
  );
}

function SystemPanel() {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.system")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("system.subtitle")}</p>
      <div className="space-y-1.5">
        <InfoRow label={t("system.version")} value="0.1.0-alpha" />
        <InfoRow label={t("system.stack")} value="FastAPI + Next.js 15 + SQLite" />
        <InfoRow label={t("system.database")} value="SQLite (dev)" />
      </div>
    </div>
  );
}

/** Links to the admin pages (users, members, audit log, service keys). */
function AdministrationPanel({ links }: { links: AdminLink[] }) {
  const t = useTranslations("sane.settings");
  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("sections.administration")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("administration.subtitle")}</p>
      <AdminLinkList links={links} />
    </div>
  );
}

function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between rounded-md bg-surface-2 px-3 py-2 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-medium">{value}</span>
    </div>
  );
}

/**
 * Developer Tools panel — admin-only. Flips the instance-level capability
 * flag and mints short-lived automation tokens. See ADR-0008.
 */
function DeveloperToolsPanel() {
  const t = useTranslations("sane");
  const dateTime = useDateTime();
  const [config, setConfig] = useState<DevConfig | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [toggling, setToggling] = useState(false);

  // Token state
  const [token, setToken] = useState<string | null>(null);
  const [tokenExpiresAt, setTokenExpiresAt] = useState<string | null>(null);
  const [tokenError, setTokenError] = useState<string | null>(null);
  const [tokenLoading, setTokenLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const toggleLabelId = useId();

  const refresh = useCallback(async () => {
    try {
      const next = await getDevConfig();
      setConfig(next);
      setLoadError(null);
    } catch (err) {
      setLoadError(
        err instanceof ApiError ? err.detail : t("settings.devTools.loadFailed"),
      );
    }
  }, [t]);

  // Subscribe-pattern: fetch from external API in a callback (not a sync
  // setState call) per react-hooks/set-state-in-effect — refresh() is kept
  // separate for event-handler reuse.
  useEffect(() => {
    let cancelled = false;
    getDevConfig()
      .then((next) => {
        if (cancelled) return;
        setConfig(next);
        setLoadError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        setLoadError(
          err instanceof ApiError ? err.detail : t("settings.devTools.loadFailed"),
        );
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const onToggle = async (next: boolean) => {
    setToggling(true);
    try {
      const updated = await setDevConfig(next);
      setConfig(updated);
      // Hide any previously minted token when disabling.
      if (!next) {
        setToken(null);
        setTokenExpiresAt(null);
      }
    } catch (err) {
      setLoadError(
        err instanceof ApiError ? err.detail : t("settings.devTools.updateFailed"),
      );
    } finally {
      setToggling(false);
    }
  };

  const onGenerate = async () => {
    setTokenError(null);
    setCopied(false);
    setTokenLoading(true);
    try {
      const result = await createAutomationToken();
      setToken(result.token);
      setTokenExpiresAt(result.expires_at);
      // Bumping the audit count is a side-effect of the mint — refresh.
      void refresh();
    } catch (err) {
      setTokenError(
        err instanceof ApiError ? err.detail : t("settings.devTools.generateFailed"),
      );
    } finally {
      setTokenLoading(false);
    }
  };

  const onCopy = async () => {
    if (!token) return;
    try {
      await navigator.clipboard.writeText(token);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setTokenError(t("settings.devTools.clipboardFailed"));
    }
  };

  if (loadError) {
    return (
      <div>
        <h2 className="text-[15px] font-semibold">{t("settings.sections.devTools")}</h2>
        <p className="mt-3 text-xs text-destructive" role="alert">
          {loadError}
        </p>
      </div>
    );
  }

  if (!config) {
    return (
      <div>
        <h2 className="text-[15px] font-semibold">{t("settings.sections.devTools")}</h2>
        <p className="mt-3 text-xs text-muted-foreground">{t("common.loading")}</p>
      </div>
    );
  }

  const enabledAt = config.developer_tools_enabled_at
    ? dateTime(config.developer_tools_enabled_at)
    : null;

  const auditOverThreshold =
    config.audit_log_rows > 0 &&
    config.audit_log_rows >= config.audit_log_threshold;

  return (
    <div>
      <h2 className="text-[15px] font-semibold">{t("settings.sections.devTools")}</h2>
      <p className="mb-4 text-xs text-muted-foreground">{t("settings.devTools.intro")}</p>

      {/* Toggle */}
      <div className="mb-5 flex items-center justify-between rounded-md bg-surface-2 px-3 py-2.5">
        <div>
          <div id={toggleLabelId} className="text-xs font-medium">
            {t("settings.devTools.enable")}
          </div>
          {config.developer_tools_enabled && enabledAt && (
            <div className="mt-0.5 text-[11px] text-muted-foreground">
              {t("settings.devTools.enabledBy", {
                who:
                  config.developer_tools_enabled_by_name ??
                  config.developer_tools_enabled_by_email ??
                  t("settings.devTools.unknownUser"),
                when: enabledAt,
              })}
            </div>
          )}
        </div>
        <Switch
          aria-labelledby={toggleLabelId}
          checked={config.developer_tools_enabled}
          disabled={toggling}
          onCheckedChange={(checked) => void onToggle(checked)}
        />
      </div>

      {/* Audit-log size alert */}
      {auditOverThreshold && (
        <div className="mb-4 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          {t("settings.devTools.auditAlert", {
            rows: config.audit_log_rows,
            threshold: config.audit_log_threshold,
          })}
        </div>
      )}

      {/* Automation token */}
      {config.developer_tools_enabled && (
        <div>
          <div className="mb-1 text-xs font-medium">{t("settings.devTools.tokenTitle")}</div>
          <p className="mb-2 text-[11px] text-muted-foreground">
            {t("settings.devTools.tokenHelp")}
          </p>
          <button
            type="button"
            onClick={() => void onGenerate()}
            disabled={tokenLoading}
            className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground transition-colors hover:opacity-90 disabled:opacity-50"
          >
            {tokenLoading
              ? t("settings.devTools.generating")
              : token
                ? t("settings.devTools.generateNew")
                : t("settings.devTools.generate")}
          </button>

          {tokenError && (
            <p className="mt-2 text-xs text-destructive" role="alert">
              {tokenError}
            </p>
          )}

          {token && (
            <div className="mt-3 space-y-2">
              <div className="flex items-center gap-2">
                <code className="flex-1 overflow-x-auto rounded-md border border-input bg-surface-2 px-3 py-2 font-mono text-xs text-foreground">
                  {token}
                </code>
                <button
                  type="button"
                  onClick={() => void onCopy()}
                  className="rounded-md border border-input bg-surface-2 px-3 py-2 text-xs font-medium transition-colors hover:bg-surface-3"
                >
                  {copied ? t("common.copied") : t("common.copy")}
                </button>
              </div>
              <p className="text-xs text-warning">{t("settings.devTools.onlyChance")}</p>
              {tokenExpiresAt && (
                <p className="text-xs text-muted-foreground">
                  {t("settings.devTools.expires", { when: dateTime(tokenExpiresAt) })}
                </p>
              )}
            </div>
          )}
        </div>
      )}

      <p className="mt-6 text-[11px] text-muted-foreground">
        {t("settings.devTools.auditRows", { count: config.audit_log_rows })}
      </p>
    </div>
  );
}
