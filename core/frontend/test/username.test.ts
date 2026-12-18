import { describe, expect, it } from "vitest";

import en from "@/messages/en.json";
import es from "@/messages/es.json";
import fr from "@/messages/fr.json";
import { isValidUsername, USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH } from "@/lib/api/auth";

describe("isValidUsername", () => {
  it("takes 3 to 150 letters, digits, dots, underscores and hyphens", () => {
    expect(isValidUsername("pat")).toBe(true);
    expect(isValidUsername("  Pat.K_1-x ")).toBe(true);
    expect(isValidUsername("a".repeat(USERNAME_MAX_LENGTH))).toBe(true);
    expect(isValidUsername("user-12345")).toBe(true);
  });

  it("refuses anything else, and the shape of a provisional name", () => {
    expect(isValidUsername("a".repeat(USERNAME_MIN_LENGTH - 1))).toBe(false);
    expect(isValidUsername("a".repeat(USERNAME_MAX_LENGTH + 1))).toBe(false);
    expect(isValidUsername("has space")).toBe(false);
    expect(isValidUsername("émile")).toBe(false);
    expect(isValidUsername("at@sign")).toBe(false);
    expect(isValidUsername("user-0a1b2c3d")).toBe(false);
    expect(isValidUsername("USER-0A1B2C3D")).toBe(false);
  });
});

describe("username strings", () => {
  it("are in every language", () => {
    for (const messages of [en, es, fr]) {
      const sane = messages.sane;
      expect(sane.common.username).toBeTruthy();
      expect(sane.validation.username).toBeTruthy();
      expect(sane.login.usernameHelp).toBeTruthy();
      expect(sane.chooseUsername.title).toBeTruthy();
      expect(sane.chooseUsername.submit).toBeTruthy();
      expect(sane.account.profile.usernameHelpProvider).toBeTruthy();
      expect(sane.account.profile.usernameHelpChosen).toBeTruthy();
      expect(sane.account.profile.usernameHelpProvisional).toBeTruthy();
      expect(sane.admin.users.provisional).toBeTruthy();
    }
  });
});
