import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  AVATAR_COLORS,
  Avatar,
  avatarColors,
  avatarInitials,
} from "../src/components/ui/avatar.js";

/** WCAG 2.1 relative luminance of a #rrggbb colour. */
function luminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = channels.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
}

describe("avatarInitials", () => {
  it("takes the first and last name's first letters", () => {
    expect(avatarInitials("Pat Lee", "x@example.com")).toBe("PL");
    expect(avatarInitials("  pat   van der lee ")).toBe("PL");
    expect(avatarInitials("Mary-Jane Watson")).toBe("MW");
    expect(avatarInitials("Pat")).toBe("P");
  });

  it("falls back to the email's name part when there is no name", () => {
    expect(avatarInitials(null, "pat.lee@example.com")).toBe("PL");
    expect(avatarInitials("", "pat@example.com")).toBe("P");
    expect(avatarInitials("   ", "sam_o+tag@example.com")).toBe("ST");
  });

  it("uses the provider's username before the email when there is no name", () => {
    expect(avatarInitials(null, "x@example.com", "pat.lee")).toBe("PL");
    expect(avatarInitials("", "x@example.com", "dougdaulton")).toBe("D");
    // A username that is itself an email reads like one.
    expect(avatarInitials(null, "x@example.com", "sam.o@example.com")).toBe("SO");
    // The display name still comes first; a blank username falls through to the email.
    expect(avatarInitials("Pat Lee", "x@example.com", "zed")).toBe("PL");
    expect(avatarInitials(null, "pat@example.com", "  ")).toBe("P");
    expect(avatarInitials(null, "pat@example.com", "🙂")).toBe("P");
  });

  it("keeps accented and non-Latin letters whole and skips symbols", () => {
    expect(avatarInitials("élodie Ørsted")).toBe("ÉØ");
    expect(avatarInitials("山田 太郎")).toBe("山太");
    expect(avatarInitials("(Pat) 🙂 Lee")).toBe("PL");
    expect(avatarInitials("élise")).toBe("É");
  });

  it("shows a question mark when there is nothing to go on", () => {
    expect(avatarInitials(null, null)).toBe("?");
    expect(avatarInitials("🙂", "@example.com")).toBe("?");
  });
});

describe("avatarColors", () => {
  it("gives every placeholder colour WCAG AA contrast (4.5:1)", () => {
    for (const { background, text } of AVATAR_COLORS) {
      expect(contrast(background, text), background).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("picks the same colours for the same seed", () => {
    expect(avatarColors("user-1")).toEqual(avatarColors("user-1"));
    expect(AVATAR_COLORS).toContainEqual(avatarColors(""));
    const picked = new Set(["a", "b", "c", "d", "e", "f", "g", "h"].map((s) => avatarColors(s)));
    expect(picked.size).toBeGreaterThan(1);
  });
});

describe("Avatar", () => {
  it("shows the initials, named for screen readers, without a picture", () => {
    const html = renderToStaticMarkup(
      createElement(Avatar, { name: "Pat Lee", email: "pat@example.com", alt: "Pat Lee" }),
    );
    expect(html).toContain('role="img"');
    expect(html).toContain('aria-label="Pat Lee"');
    expect(html).toContain(">PL</span>");
    expect(html).not.toContain("<img");
    const { background } = avatarColors("pat@example.com");
    expect(html).toContain(`background-color:${background}`);
  });

  it("takes the initials from the username when there is no name", () => {
    const html = renderToStaticMarkup(
      createElement(Avatar, { username: "doug.daulton", email: "x@example.com", alt: "" }),
    );
    expect(html).toContain(">DD</span>");
  });

  it("shows the picture with its alt text when there is one", () => {
    const html = renderToStaticMarkup(
      createElement(Avatar, {
        src: "/api/v1/auth/me/picture?v=abc",
        name: "Pat Lee",
        alt: "Profile picture of Pat Lee",
        size: 80,
      }),
    );
    expect(html).toContain('<img src="/api/v1/auth/me/picture?v=abc"');
    expect(html).toContain('alt="Profile picture of Pat Lee"');
    expect(html).toContain('width="80"');
    expect(html).not.toContain(">PL<");
    expect(html).not.toContain('role="img"');
  });

  it("is hidden from screen readers when decorative", () => {
    const html = renderToStaticMarkup(createElement(Avatar, { email: "pat@example.com", alt: "" }));
    expect(html).toContain('aria-hidden="true"');
    expect(html).not.toContain("aria-label");
    expect(html).toContain(">P</span>");
  });
});
