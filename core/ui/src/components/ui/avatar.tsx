"use client"

import * as React from "react"

import { cn } from "../../lib/utils.js"

/**
 * Background and text colours for the initials placeholder. White text on
 * each background passes WCAG 2.1 AA for normal text (4.5:1 or better; the
 * unit tests check every pair), in light and dark mode alike.
 */
export const AVATAR_COLORS: ReadonlyArray<{ background: string; text: string }> = [
  { background: "#1d4ed8", text: "#ffffff" }, // blue
  { background: "#047857", text: "#ffffff" }, // green
  { background: "#b91c1c", text: "#ffffff" }, // red
  { background: "#7e22ce", text: "#ffffff" }, // purple
  { background: "#a1460b", text: "#ffffff" }, // amber
  { background: "#be185d", text: "#ffffff" }, // pink
  { background: "#0f766e", text: "#ffffff" }, // teal
  { background: "#4338ca", text: "#ffffff" }, // indigo
  { background: "#374151", text: "#ffffff" }, // grey
]

const LETTER_OR_DIGIT = /[\p{L}\p{N}]/u

/** The user-perceived characters of `text` (an emoji or accented letter is one). */
function graphemes(text: string): string[] {
  const Segmenter = (Intl as { Segmenter?: typeof Intl.Segmenter }).Segmenter
  if (Segmenter) {
    return Array.from(new Segmenter(undefined, { granularity: "grapheme" }).segment(text), (s) => s.segment)
  }
  return Array.from(text)
}

/** The first letter or digit of `word`, upper-cased; "" when it has none. */
function firstLetter(word: string): string {
  const found = graphemes(word).find((g) => LETTER_OR_DIGIT.test(g))
  return found ? found.toLocaleUpperCase() : ""
}

/**
 * The initials shown when a user has no picture: from the display name
 * ("Pat Lee" → "PL", "Pat" → "P"), else from the username their sign-in
 * provider gave ("pat.lee" → "PL"), else from the email's name part
 * ("pat.lee@example.com" → "PL"), else "?". The same order Sane uses to
 * name a person.
 */
export function avatarInitials(
  name?: string | null,
  email?: string | null,
  username?: string | null
): string {
  const words = (text: string) =>
    text
      .split(/[\s._+-]+/u)
      .map(firstLetter)
      .filter(Boolean)
  const fromName = name?.trim() ? words(name.trim()) : []
  const fromUsername =
    fromName.length === 0 && username?.trim() ? words(username.trim().split("@")[0] ?? "") : []
  const parts =
    fromName.length > 0
      ? fromName
      : fromUsername.length > 0
        ? fromUsername
        : words((email ?? "").split("@")[0] ?? "")
  if (parts.length === 0) return "?"
  return parts.length === 1 ? parts[0] : parts[0] + parts[parts.length - 1]
}

/** The placeholder colours for `seed` (a user id, say): the same seed, the same colours. */
export function avatarColors(seed: string): { background: string; text: string } {
  let hash = 0
  for (const unit of seed) {
    hash = (hash * 31 + unit.codePointAt(0)!) >>> 0
  }
  return AVATAR_COLORS[hash % AVATAR_COLORS.length]
}

export interface AvatarProps extends Omit<React.HTMLAttributes<HTMLSpanElement>, "children"> {
  /** The picture's URL; null or absent shows the initials. */
  src?: string | null
  /** Display name, for the initials. */
  name?: string | null
  /** Username from the sign-in provider, for the initials when there is no name. */
  username?: string | null
  /** Email, for the initials when there is no name or username. */
  email?: string | null
  /** What picks the placeholder colour; defaults to the email, then the name. */
  seed?: string | null
  /**
   * Text alternative, such as "Profile picture of Pat Lee". Pass "" when the
   * person's name is already next to the avatar, so screen readers skip it.
   */
  alt: string
  /** Width and height in pixels (default 32). */
  size?: number
}

/**
 * A user's profile picture, or their initials on a coloured circle when
 * there is none (or the picture doesn't load).
 */
function Avatar({
  src,
  name,
  username,
  email,
  seed,
  alt,
  size = 32,
  className,
  style,
  ...props
}: AvatarProps) {
  const [failedSrc, setFailedSrc] = React.useState<string | null>(null)
  const showPicture = Boolean(src) && failedSrc !== src
  const colors = avatarColors(seed || email || name || "")
  const decorative = alt === ""

  return (
    <span
      data-slot="avatar"
      className={cn(
        "relative inline-flex shrink-0 items-center justify-center overflow-hidden rounded-full font-semibold select-none",
        className
      )}
      style={{
        width: size,
        height: size,
        fontSize: Math.max(10, Math.round(size * 0.4)),
        ...(showPicture ? {} : { backgroundColor: colors.background, color: colors.text }),
        ...style,
      }}
      {...(showPicture
        ? {}
        : decorative
          ? { "aria-hidden": true }
          : { role: "img", "aria-label": alt })}
      {...props}
    >
      {showPicture ? (
        // A plain img: the picture is already small, and next/image would
        // tie this package to Next's image loader.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={src!}
          alt={alt}
          width={size}
          height={size}
          className="h-full w-full object-cover"
          onError={() => setFailedSrc(src ?? null)}
        />
      ) : (
        <span aria-hidden="true">{avatarInitials(name, email, username)}</span>
      )}
    </span>
  )
}

export { Avatar }
