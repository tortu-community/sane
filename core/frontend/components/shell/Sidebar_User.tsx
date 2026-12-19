"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { LogOutIcon } from "lucide-react";
import { Avatar } from "@tortu-ai/sane-ui/ui/avatar";

import { signOut } from "@/lib/auth/sign-out";
import { useAuthStore } from "@/lib/stores/auth";
import { useActiveModule } from "@/lib/hooks/Use_Active_Module";
import { userLabel } from "@/lib/users/label";

/**
 * User identity pinned at the bottom of the sidebar.
 * Clicking the identity navigates to /account; the button beside it signs out.
 */
export function SidebarUser() {
  const router = useRouter();
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);
  const loading = useAuthStore((s) => s.loading);
  const { isShellPage } = useActiveModule();

  if (!user) return null;

  return (
    <div className="flex items-center border-t border-border">
      <Link
        href="/account"
        className={`flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2.5 transition-colors hover:bg-surface-1 ${
          isShellPage ? "bg-surface-1" : ""
        }`}
      >
        {/* Decorative: the name or email is right beside it. */}
        <Avatar
          src={user.picture_small_url}
          name={user.display_name}
          username={user.username}
          email={user.email}
          seed={user.id}
          alt=""
          size={30}
        />
        <div className="min-w-0">
          <div className="truncate text-xs font-medium">{userLabel(user)}</div>
        </div>
      </Link>
      <button
        type="button"
        onClick={() => void signOut(logout, (href) => router.replace(href))}
        disabled={loading}
        aria-label="Sign out"
        title="Sign out"
        className="mr-2 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-surface-1 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50"
      >
        <LogOutIcon className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
}
