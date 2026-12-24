import Link from "next/link";

export const REPO_URL = "https://github.com/sachin-11/enterprise-rag-bedrock";

const LINK = "rounded text-gray-600 transition-colors hover:text-gray-900 hover:underline";

export function Footer() {
  return (
    <footer className="mt-16 flex w-full flex-col items-center justify-between gap-3 border-t border-gray-200 py-6 text-sm sm:flex-row">
      <p className="text-gray-500">Enterprise RAG</p>
      <nav aria-label="Footer" className="flex flex-wrap justify-center gap-x-6 gap-y-2">
        <a href={REPO_URL} target="_blank" rel="noreferrer" className={LINK}>
          GitHub
        </a>
        <a href={`${REPO_URL}#architecture`} target="_blank" rel="noreferrer" className={LINK}>
          Architecture
        </a>
        <Link href="/privacy" className={LINK}>
          Privacy
        </Link>
      </nav>
    </footer>
  );
}
