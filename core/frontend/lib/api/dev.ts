/**
 * Developer Tools API client — mirrors backend/app/dev/router.py.
 *
 * All calls return 404 when the caller is not an admin OR the capability is
 * disabled (see ADR-0008). `getDevConfig` is the exception — it requires
 * admin but not the capability flag, so the UI can render the toggle.
 */

import { api } from "./client";

export interface DevConfig {
  developer_tools_enabled: boolean;
  developer_tools_enabled_at: string | null;
  developer_tools_enabled_by_email: string | null;
  /** Who turned them on: display name, else username. */
  developer_tools_enabled_by_name?: string | null;
  audit_log_rows: number;
  audit_log_threshold: number;
}

export interface AutomationTokenResponse {
  token: string;
  expires_at: string;
}

export function getDevConfig(): Promise<DevConfig> {
  return api<DevConfig>("/api/v1/dev/config");
}

export function setDevConfig(enabled: boolean): Promise<DevConfig> {
  return api<DevConfig>("/api/v1/dev/config", {
    method: "PUT",
    body: { developer_tools_enabled: enabled },
  });
}

export function createAutomationToken(): Promise<AutomationTokenResponse> {
  return api<AutomationTokenResponse>("/api/v1/dev/automation-token", {
    method: "POST",
  });
}
