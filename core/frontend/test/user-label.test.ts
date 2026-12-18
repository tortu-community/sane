import { describe, expect, it } from "vitest";

import en from "@/messages/en.json";
import es from "@/messages/es.json";
import fr from "@/messages/fr.json";
import { userLabel, userShortLabel } from "@/lib/users/label";

describe("userLabel", () => {
  it("shows the display name, else the username, else the email", () => {
    const email = "doug@example.com";
    expect(userLabel({ email, display_name: "Doug Daulton", username: "dougdaulton" })).toBe(
      "Doug Daulton",
    );
    expect(userLabel({ email, display_name: null, username: "dougdaulton" })).toBe("dougdaulton");
    expect(userLabel({ email, display_name: "  ", username: "dougdaulton" })).toBe("dougdaulton");
    // Every account has a username now; the email stays only as a safety net.
    expect(userLabel({ email, display_name: null, username: null })).toBe(email);
    expect(userLabel({ email, username: "   " })).toBe(email);
    expect(userLabel({ email })).toBe(email);
  });

  it("greets by the email's name part only when there is nothing better", () => {
    expect(userShortLabel({ email: "doug@example.com", username: "dougdaulton" })).toBe(
      "dougdaulton",
    );
    expect(userShortLabel({ email: "doug@example.com" })).toBe("doug");
    expect(userShortLabel({ email: "@example.com" })).toBe("@example.com");
  });
});

describe("person strings", () => {
  // The admin strings that name a person take {name}, so they show the label, not the email.
  const NAMED = {
    users: ["viewUser", "deleteUser", "confirmBody", "deletedMessage"],
    members: [
      "removeMember",
      "roleFor",
      "confirmRemoveBody",
      "removed",
      "roleChanged",
      "approveRequest",
      "declineRequest",
      "approved",
      "declined",
    ],
  } as const;

  it.each([
    ["en", en],
    ["es", es],
    ["fr", fr],
  ])("%s names people with {name}", (_lang, messages) => {
    const admin = messages.sane.admin as unknown as Record<string, Record<string, string>>;
    for (const [section, keys] of Object.entries(NAMED)) {
      for (const key of keys) {
        const text = admin[section][key];
        expect(text, `${section}.${key}`).toContain("{name}");
        expect(text, `${section}.${key}`).not.toContain("{email}");
      }
    }
    expect(admin.users.username).toBeTruthy();
    expect(admin.members.name).toBeTruthy();
  });
});
