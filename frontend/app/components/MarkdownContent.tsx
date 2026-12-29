import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

interface MarkdownNode {
  type: string;
  value?: string;
  url?: string;
  children?: MarkdownNode[];
}

const CITATION_URL = "#citation-";

/** Turns "[2]" in running text into a link. Code is left alone: it is not a text node. */
function linkCitations() {
  const visit = (node: MarkdownNode) => {
    if (!node.children || node.type === "link") return;
    node.children = node.children.flatMap((child) => {
      visit(child);
      if (child.type !== "text" || !child.value) return [child];
      return child.value
        .split(/(\[\d{1,2}\])/)
        .filter(Boolean)
        .map((part): MarkdownNode => {
          const number = /^\[(\d+)\]$/.exec(part)?.[1];
          const text = { type: "text", value: part };
          return number ? { type: "link", url: `${CITATION_URL}${number}`, children: [text] } : text;
        });
    });
  };
  return visit;
}

interface MarkdownContentProps {
  content: string;
  /** Returns what a click on "[number]" does, or undefined to leave it as plain text. */
  citationAction?: (number: number) => { label: string; onClick: () => void } | undefined;
}

export default function MarkdownContent({ content, citationAction }: MarkdownContentProps) {
  return (
    <div className="[&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
      <ReactMarkdown
        remarkPlugins={citationAction ? [remarkGfm, linkCitations] : [remarkGfm]}
        components={{
          p: ({ children }) => <p className="mb-2 last:mb-0">{children}</p>,
          strong: ({ children }) => <strong className="font-semibold">{children}</strong>,
          ul: ({ children }) => <ul className="my-2 list-disc space-y-1 pl-5">{children}</ul>,
          ol: ({ children }) => <ol className="my-2 list-decimal space-y-1 pl-5">{children}</ol>,
          li: ({ children }) => <li className="leading-relaxed">{children}</li>,
          a: ({ children, href }) => {
            if (href?.startsWith(CITATION_URL)) {
              const action = citationAction?.(Number(href.slice(CITATION_URL.length)));
              if (!action) return <>{children}</>;
              return (
                <button
                  type="button"
                  onClick={action.onClick}
                  aria-label={action.label}
                  title={action.label}
                  className="rounded px-0.5 font-medium text-blue-700 hover:bg-blue-50 hover:underline"
                >
                  {children}
                </button>
              );
            }
            return (
              <a href={href} target="_blank" rel="noreferrer" className="text-blue-600 underline hover:text-blue-700">
                {children}
              </a>
            );
          },
          code: ({ children }) => (
            <code className="rounded bg-gray-100 px-1 py-0.5 font-mono text-xs">{children}</code>
          ),
          pre: ({ children }) => (
            <pre className="my-2 overflow-x-auto rounded-md bg-gray-900 p-2 text-xs text-gray-100">{children}</pre>
          ),
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
