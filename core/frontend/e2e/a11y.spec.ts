// SPDX-License-Identifier: Apache-2.0
/**
 * Accessibility gate for sane-core's own screens.
 *
 * Every page below is scanned by axe-core with the WCAG 2.0 and 2.1 A and AA
 * rules, in the light and the dark theme, and any violation fails the test.
 * WCAG AA is the release gate; AAA is the goal (core/docs/ACCESSIBILITY.md).
 *
 * There are no exceptions. If one is ever needed (a design call nobody has
 * made yet), scope it to one rule on one selector with `.exclude()` or
 * `.disableRules()` on that page only, with a comment saying why and who
 * owns the decision, and call it out in the pull request.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type TestInfo } from "@playwright/test";

import { storageStatePath } from "./env";

/** The signed-in user global-setup.ts makes (a Sane admin and a group admin). */
const A11Y_EMAIL = "a11y-admin@example.com";

const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const THEMES = ["light", "dark"] as const;

/** Keeps the run hermetic: nothing leaves localhost (Gravatar, for one). */
async function stayLocal(page: Page) {
  await page.route(/^https?:\/\/(?!localhost[:/]|127\.0\.0\.1[:/])/, (route) =>
    route.abort("blockedbyclient"),
  );
}

/** Checks the theme next-themes applied matches the emulated color scheme. */
async function expectTheme(page: Page, theme: (typeof THEMES)[number]) {
  const html = page.locator("html");
  if (theme === "dark") await expect(html).toHaveClass(/\bdark\b/);
  else await expect(html).not.toHaveClass(/\bdark\b/);
}

async function expectNoViolations(page: Page, testInfo: TestInfo, label: string) {
  await page.waitForLoadState("networkidle");
  const results = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  if (results.violations.length > 0) {
    await testInfo.attach(`axe-${label}.json`, {
      body: JSON.stringify(results.violations, null, 2),
      contentType: "application/json",
    });
  }
  const found = results.violations.map((v) => ({
    rule: v.id,
    impact: v.impact,
    help: v.help,
    nodes: v.nodes.map((n) => ({
      target: n.target.join(" "),
      summary: n.failureSummary,
    })),
  }));
  expect(found, `axe found WCAG A/AA violations on ${label}`).toEqual([]);
}

for (const theme of THEMES) {
  test.describe(`signed out, ${theme}`, () => {
    test.use({ colorScheme: theme });

    test.beforeEach(async ({ page }) => {
      await stayLocal(page);
    });

    test("login", async ({ page }, testInfo) => {
      await page.goto("/login");
      await expect(page.getByLabel("Email me a sign-in link")).toBeVisible();
      await expect(page.getByLabel("Password")).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "login");
    });

    test("login, create an account", async ({ page }, testInfo) => {
      await page.goto("/login");
      await page.getByRole("button", { name: "Create an account" }).click();
      await expect(page.getByRole("button", { name: "Create account" })).toBeVisible();
      await expectNoViolations(page, testInfo, "login-register");
    });

    test("check your email", async ({ page }, testInfo) => {
      await page.goto("/auth/check-email");
      await expect(page.getByRole("link", { name: "Back to sign in" })).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "check-email");
    });

    test("verify, no token", async ({ page }, testInfo) => {
      await page.goto("/auth/verify");
      await expect(page.getByText("No sign-in link found")).toBeVisible();
      await expectNoViolations(page, testInfo, "verify-missing-token");
    });

    test("verify, used or expired link", async ({ page }, testInfo) => {
      await page.goto("/auth/verify?token=not-a-real-token");
      await expect(page.getByText("That link can no longer be used")).toBeVisible();
      await expect(page.getByLabel("Email")).toBeVisible();
      await expectNoViolations(page, testInfo, "verify-refused");
    });

    test("two-step sign-in", async ({ page }, testInfo) => {
      await page.goto("/login/two-step");
      await expect(page.getByLabel("Code from your authenticator app")).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "two-step");
    });

    test("two-step sign-in, with a recovery code", async ({ page }, testInfo) => {
      await page.goto("/login/two-step");
      await page.getByRole("button", { name: "Use a recovery code" }).click();
      await expect(page.getByLabel("Recovery code")).toBeVisible();
      await expectNoViolations(page, testInfo, "two-step-recovery");
    });
  });

  test.describe(`signed in, ${theme}`, () => {
    test.use({ colorScheme: theme, storageState: storageStatePath });

    test.beforeEach(async ({ page }) => {
      await stayLocal(page);
    });

    test("home, with the group switcher", async ({ page }, testInfo) => {
      await page.goto("/dashboard");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      const switcher = page.getByLabel("Group", { exact: true });
      await expect(switcher).toBeVisible();
      await expect(switcher).toHaveValue(/.+/);
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "dashboard");
    });

    test("home, a module opened in the sidebar", async ({ page }, testInfo) => {
      await page.goto("/dashboard");
      await page.getByRole("button", { name: "Expand Quarry" }).click();
      await expect(page.getByRole("button", { name: "Collapse Quarry" })).toBeVisible();
      await expectNoViolations(page, testInfo, "dashboard-module-open");
    });

    test("account and profile", async ({ page }, testInfo) => {
      await page.goto("/account");
      await expect(page.getByRole("heading", { name: "Account", level: 1 })).toBeVisible();
      await expect(page.getByLabel("Email")).toHaveValue(A11Y_EMAIL);
      await expect(page.getByRole("button", { name: "System" })).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "account");
    });

    test("account, sent to turn on two-step sign-in", async ({ page }, testInfo) => {
      await page.goto("/account?two_step=required#two-step");
      await expect(page.getByRole("heading", { name: "Two-step sign-in" })).toBeVisible();
      await expect(page.getByText("Admins must turn on two-step sign-in")).toBeVisible();
      await expect(page.getByRole("button", { name: "Turn on two-step sign-in" })).toBeVisible();
      await expectNoViolations(page, testInfo, "account-two-step-required");
    });

    const SETTINGS_SECTIONS = [
      "Modules",
      "Connections",
      "Domains",
      "Appearance",
      "Security",
      "System",
      // Admin only: the user from global-setup.ts is a Sane admin.
      "Administration",
      "Developer Tools",
    ];

    for (const section of SETTINGS_SECTIONS) {
      test(`settings, ${section}`, async ({ page }, testInfo) => {
        await page.goto("/settings");
        const nav = page.getByRole("navigation", { name: "Settings sections" });
        await nav.getByRole("button", { name: section }).click();
        await expect(page.getByRole("heading", { name: section, level: 2 })).toBeVisible();
        if (section === "Administration") {
          await expect(page.getByRole("link", { name: /^Audit log/ })).toBeVisible();
        }
        if (section === "Developer Tools") {
          await expect(page.getByRole("switch", { name: "Enable developer tools" })).toBeVisible();
        }
        await expectNoViolations(page, testInfo, `settings-${section}`);
      });
    }

    // Admin pages. The user is a Sane admin and the admin of the active
    // group, so every page and every section renders.
    test("admin home", async ({ page }, testInfo) => {
      await page.goto("/admin");
      await expect(page.getByRole("heading", { name: "Admin", level: 1 })).toBeVisible();
      await expect(page.getByRole("link", { name: /^Users/ })).toBeVisible();
      await expectNoViolations(page, testInfo, "admin");
    });

    test("admin, users", async ({ page }, testInfo) => {
      await page.goto("/admin/users");
      await expect(page.getByRole("heading", { name: "Users", level: 1 })).toBeVisible();
      const table = page.getByRole("table", { name: "Users" });
      await expect(table.getByText("a11y-admin@example.com")).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "admin-users");
    });

    test("admin, users, sorted and a user opened", async ({ page }, testInfo) => {
      await page.goto("/admin/users");
      const table = page.getByRole("table", { name: "Users" });
      await expect(table.getByText("a11y-guest@example.com")).toBeVisible();
      await table.getByRole("button", { name: "Email", exact: true }).click();
      await expect(table.getByRole("columnheader", { name: "Email", exact: true })).toHaveAttribute(
        "aria-sort",
        "ascending",
      );
      await page.getByRole("button", { name: "View a11y-guest", exact: true }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText("Groups", { exact: true })).toBeVisible();
      await expectNoViolations(page, testInfo, "admin-users-detail");
    });

    test("admin, users, delete asks first", async ({ page }, testInfo) => {
      await page.goto("/admin/users");
      await page.getByRole("button", { name: "Delete a11y-guest", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Delete this user?" });
      await expect(dialog).toBeVisible();
      await expectNoViolations(page, testInfo, "admin-users-confirm");
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toBeHidden();
    });

    test("admin, users, print view", async ({ page }) => {
      await page.goto("/admin/users");
      await expect(page.getByRole("table", { name: "Users" })).toBeVisible();
      await page.emulateMedia({ media: "print" });
      await expect(page.getByRole("complementary", { name: "Sidebar" })).toBeHidden();
      await expect(page.getByRole("button", { name: "Print" })).toBeHidden();
      await expect(page.getByRole("table", { name: "Users" })).toBeVisible();
    });

    test("admin, members", async ({ page }, testInfo) => {
      await page.goto("/admin/members");
      await expect(page.getByRole("heading", { name: "Members", level: 1 })).toBeVisible();
      await expect(
        page.getByRole("table", { name: "Members of Accessibility crew" }).getByText(A11Y_EMAIL),
      ).toBeVisible();
      await expect(
        page.getByRole("table", { name: "Requests to join" }).getByText("a11y-guest@example.com"),
      ).toBeVisible();
      await expect(
        page.getByRole("table", { name: "Open invites" }).getByText("a11y-invitee@example.com"),
      ).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "admin-members");
    });

    test("admin, members, revoke asks first", async ({ page }, testInfo) => {
      await page.goto("/admin/members");
      await page.getByRole("button", { name: "Revoke a11y-invitee@example.com" }).click();
      const dialog = page.getByRole("dialog", { name: "Revoke this invite?" });
      await expect(dialog).toBeVisible();
      await expectNoViolations(page, testInfo, "admin-members-confirm");
    });

    test("admin, audit log", async ({ page }, testInfo) => {
      await page.goto("/admin/audit");
      await expect(page.getByRole("heading", { name: "Audit log", level: 1 })).toBeVisible();
      const table = page.getByRole("table", { name: /^Audit log/ });
      await expect(table.getByText("service_key.issue").first()).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "admin-audit");
    });

    test("admin, audit log, filtered to the group", async ({ page }, testInfo) => {
      await page.goto("/admin/audit");
      await page.getByLabel("Rows from").selectOption({ label: "Accessibility crew" });
      await page.getByLabel("Action", { exact: true }).fill("membership.");
      await page.getByRole("button", { name: "Apply filters" }).click();
      const table = page.getByRole("table", { name: "Audit log: Accessibility crew" });
      await expect(table.getByText("membership.request")).toBeVisible();
      await expectNoViolations(page, testInfo, "admin-audit-filtered");
    });

    test("admin, service keys", async ({ page }, testInfo) => {
      await page.goto("/admin/keys");
      await expect(page.getByRole("heading", { name: "Service keys", level: 1 })).toBeVisible();
      await expect(
        page
          .getByRole("table", { name: "Keys for Accessibility crew" })
          .getByText("Accessibility sensor"),
      ).toBeVisible();
      await expect(page.getByRole("table", { name: "App keys" })).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "admin-keys");
    });

    test("admin, service keys, issue a key", async ({ page }, testInfo) => {
      await page.goto("/admin/keys");
      await page.getByRole("button", { name: "Issue a key" }).last().click();
      const form = page.getByRole("dialog", { name: "Issue a key" });
      await expect(form).toBeVisible();
      await expectNoViolations(page, testInfo, "admin-keys-issue-form");
      await form.getByLabel("Name", { exact: true }).fill(`a11y ${theme}`);
      await form.getByRole("checkbox", { name: "group.view", exact: true }).check();
      await form.getByRole("button", { name: "Issue key" }).click();
      const shown = page.getByRole("dialog", { name: "Copy your new key" });
      await expect(shown.getByText("You won't see this key again", { exact: false })).toBeVisible();
      await expect(shown.getByLabel("Service key")).toHaveValue(/^sane_/);
      await expectNoViolations(page, testInfo, "admin-keys-issued");
    });

    test("admin, plugins", async ({ page }, testInfo) => {
      await page.goto("/admin/plugins");
      await expect(page.getByRole("heading", { name: "Plugins", level: 1 })).toBeVisible();
      await expect(page.getByText("Switching a plugin off keeps its data.")).toBeVisible();
      await expectTheme(page, theme);
      await expectNoViolations(page, testInfo, "admin-plugins");
    });
  });
}
