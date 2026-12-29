"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthProvider";
import type { AuthUser } from "../lib/auth";

export function AccountMenu({ user }: { user: AuthUser }) {
  const router = useRouter();
  const { logout } = useAuth();
  const [isOpen, setIsOpen] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    const closeOutside = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setIsOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [isOpen]);

  const handleLogout = async () => {
    setIsLoggingOut(true);
    setError(null);
    try {
      await logout();
      router.push("/login");
    } catch (err) {
      // Only the server can clear the session cookies, so the user is still logged in.
      setError(`You're still logged in. ${(err as Error).message}`);
      setIsLoggingOut(false);
    }
  };

  return (
    <div
      ref={containerRef}
      className="relative shrink-0"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !isOpen) return;
        setIsOpen(false);
        buttonRef.current?.focus();
      }}
      onBlur={(event) => {
        // Tabbing past the menu closes it. A click on plain text inside has no new focus target.
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setIsOpen(false);
      }}
    >
      <button
        ref={buttonRef}
        type="button"
        onClick={() => {
          setIsOpen((open) => !open);
          setError(null);
        }}
        aria-expanded={isOpen}
        aria-controls="account-menu"
        className="flex h-9 w-9 items-center justify-center rounded-full bg-blue-600 text-sm font-semibold uppercase text-white transition-colors hover:bg-blue-700"
      >
        <span aria-hidden="true">{user.email.charAt(0)}</span>
        <span className="sr-only">Account</span>
      </button>

      <div
        id="account-menu"
        hidden={!isOpen}
        className="absolute right-0 top-full mt-2 w-72 max-w-[calc(100vw-2rem)] rounded-lg border border-gray-200 bg-white text-sm text-gray-900 shadow-lg"
      >
        <div className="border-b border-gray-200 px-4 py-3">
          <p className="font-medium [overflow-wrap:anywhere]">{user.is_demo ? "Demo visitor" : user.email}</p>
          <p className="mt-0.5 text-xs text-gray-600 [overflow-wrap:anywhere]">
            {user.is_demo ? "No account" : `${user.is_admin ? "Admin" : "Member"} of ${user.tenant_id}`}
          </p>
        </div>
        <div className="p-1.5">
          {!user.is_demo && (
            <Link
              href="/connect"
              onClick={() => setIsOpen(false)}
              className="block rounded-md px-2.5 py-2 font-medium text-gray-700 hover:bg-gray-100"
            >
              Connect AI tools
            </Link>
          )}
          <button
            type="button"
            onClick={() => void handleLogout()}
            disabled={isLoggingOut}
            className="w-full rounded-md px-2.5 py-2 text-left font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-60"
          >
            {isLoggingOut ? "Logging out…" : user.is_demo ? "Leave the demo" : "Log out"}
          </button>
          {error && (
            <p role="alert" className="px-2.5 pb-2 pt-1 text-xs text-red-700">
              {error}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
