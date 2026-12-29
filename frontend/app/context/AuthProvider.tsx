"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useToast } from "../components/Toasts";
import {
  confirmSignup as apiConfirmSignup,
  login as apiLogin,
  logout as apiLogout,
  me as apiMe,
  SESSION_EXPIRED_EVENT,
  signup as apiSignup,
  startDemo as apiStartDemo,
  type AuthUser,
} from "../lib/auth";

interface AuthContextValue {
  user: AuthUser | null;
  loading: boolean;
  /** Set when the session couldn't be checked, which is not the same as being logged out. */
  error: string | null;
  retry: () => void;
  login: (email: string, password: string) => Promise<void>;
  signup: (email: string, password: string, orgSlug: string) => Promise<void>;
  confirmSignup: (email: string, code: string) => Promise<void>;
  logout: () => Promise<void>;
  startDemo: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);

  const [error, setError] = useState<string | null>(null);

  const retry = useCallback(() => {
    setLoading(true);
    setError(null);
    apiMe()
      .then(setUser)
      .catch((err: Error) => {
        setUser(null);
        setError(err.message);
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    retry();
  }, [retry]);

  const showToast = useToast();
  const lastUser = useRef<AuthUser | null>(null);
  useEffect(() => {
    lastUser.current = user;
  }, [user]);

  useEffect(() => {
    const handleExpired = () => {
      // Also fires for visitors who never logged in, and once per failed request.
      if (lastUser.current?.is_demo) showToast("Your demo session has ended. You can start a new one.", "error");
      else if (lastUser.current) showToast("Your session has ended. Please log in again.", "error");
      lastUser.current = null;
      setUser(null);
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, handleExpired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, handleExpired);
  }, [showToast]);

  const login = useCallback(async (email: string, password: string) => {
    const authUser = await apiLogin(email, password);
    setUser(authUser);
    setError(null);
  }, []);

  const signup = useCallback(async (email: string, password: string, orgSlug: string) => {
    await apiSignup(email, password, orgSlug);
  }, []);

  const confirmSignup = useCallback(async (email: string, code: string) => {
    await apiConfirmSignup(email, code);
  }, []);

  const logout = useCallback(async () => {
    await apiLogout();
    setUser(null);
  }, []);

  const startDemo = useCallback(async () => {
    setUser(await apiStartDemo());
    setError(null);
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, error, retry, login, signup, confirmSignup, logout, startDemo }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used within an AuthProvider");
  return context;
}
