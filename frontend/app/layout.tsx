import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { Nav } from "./components/Nav";
import { ToastProvider } from "./components/Toasts";
import { AuthProvider } from "./context/AuthProvider";
import "./globals.css";

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  title: { default: "Enterprise RAG", template: "%s · Enterprise RAG" },
  description: "Ask questions about your company's documents and get answers with sources.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      {/* Nav renders here (not per route group) so it's identical and always
          present — landing page, auth pages, and the protected app all get
          the same chrome, just with different content on the right (auth
          links vs. the logged-in user menu). */}
      <body
        className={`${inter.className} flex h-screen flex-col supports-[height:100dvh]:h-dvh overflow-hidden bg-gray-50 bg-[radial-gradient(ellipse_80%_50%_at_50%_-20%,rgba(59,130,246,0.08),transparent)] text-gray-900`}
      >
        <a
          href="#content"
          className="sr-only z-50 rounded-md bg-white px-4 py-2 text-sm font-medium text-blue-700 shadow-lg focus:not-sr-only focus:absolute focus:left-4 focus:top-3"
        >
          Skip to content
        </a>
        <ToastProvider>
          <AuthProvider>
            <Nav />
            <div id="content" tabIndex={-1} className="flex min-h-0 flex-1 flex-col focus:outline-none">
              {children}
            </div>
          </AuthProvider>
        </ToastProvider>
      </body>
    </html>
  );
}
