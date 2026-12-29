import Link from "next/link";
import { Footer, REPO_URL } from "./components/Footer";
import { ProductPreview } from "./components/ProductPreview";
import { RedirectSignedIn } from "./components/RedirectSignedIn";
import { TryDemoButton } from "./components/TryDemoButton";

const features = [
  {
    title: "Finds the right passage",
    description: "Searches by meaning, then re-ranks the results to put the best passage first.",
  },
  {
    title: "Your data stays yours",
    description: "Each workspace can access only its own documents.",
  },
  {
    title: "Verify every claim",
    description: "Open the source behind an answer.",
  },
];

const steps = [
  {
    title: "Upload",
    description: "An admin adds PDF or Word files. AWS Bedrock Knowledge Bases splits them into passages and indexes them.",
  },
  {
    title: "Search",
    description: "A follow-up question is first rewritten to stand on its own. The search then covers only your workspace.",
  },
  {
    title: "Check access",
    description: "Every passage found is checked again: members see only documents that were shared with them.",
  },
  {
    title: "Re-rank",
    description: "A second model scores each passage against the question and keeps the best four.",
  },
  {
    title: "Answer",
    description: "The answer is written only from those passages, with numbered sources you can open.",
  },
];

export default function Home() {
  return (
    <main className="min-h-0 w-full flex-1 overflow-y-auto">
      <RedirectSignedIn />
      <div className="mx-auto flex max-w-5xl flex-col items-center px-6 pt-10 sm:pt-14">
        <span className="mb-4 rounded-full bg-blue-50 px-3 py-1 text-xs font-medium text-blue-700">
          Document search powered by AWS Bedrock
        </span>
        <h1 className="text-center text-4xl font-bold tracking-tight text-gray-900 sm:text-5xl">
          Ask questions about your documents
        </h1>
        <p className="mt-4 max-w-xl text-center text-base text-gray-600">
          Upload PDF and Word files, ask in plain language, and get answers that show where they came from.
        </p>

        <div className="mt-7 flex gap-3">
          <Link
            href="/signup"
            className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-700"
          >
            Sign up
          </Link>
          <Link
            href="/login"
            className="rounded-lg border border-gray-300 bg-white px-5 py-2.5 text-sm font-medium text-gray-700 shadow-sm transition-colors hover:border-gray-400"
          >
            Log in
          </Link>
        </div>
        <TryDemoButton className="mt-4 w-full max-w-xs" />

        <div className="mt-10 w-full max-w-4xl">
          <ProductPreview />
        </div>

        <div className="mt-12 grid w-full gap-6 sm:grid-cols-3">
          {features.map((feature) => (
            <div key={feature.title} className="rounded-xl border border-gray-200 bg-white p-5 shadow-sm">
              <h2 className="text-sm font-semibold text-gray-900">{feature.title}</h2>
              <p className="mt-1.5 text-sm leading-relaxed text-gray-600">{feature.description}</p>
            </div>
          ))}
        </div>

        <section aria-labelledby="how-it-works" className="mt-16 w-full">
          <h2 id="how-it-works" className="text-center text-2xl font-bold tracking-tight text-gray-900">
            How it works
          </h2>
          <ol className="mt-8 grid gap-6 sm:grid-cols-2 lg:grid-cols-5">
            {steps.map((step, index) => (
              <li key={step.title}>
                <span
                  aria-hidden="true"
                  className="flex h-7 w-7 items-center justify-center rounded-full bg-slate-900 text-xs font-semibold text-white"
                >
                  {index + 1}
                </span>
                <h3 className="mt-3 text-sm font-semibold text-gray-900">{step.title}</h3>
                <p className="mt-1 text-sm leading-relaxed text-gray-600">{step.description}</p>
              </li>
            ))}
          </ol>
          <p className="mt-8 text-center text-xs text-gray-500">
            The{" "}
            <a href={REPO_URL} target="_blank" rel="noreferrer" className="font-medium text-blue-700 hover:underline">
              source code
            </a>{" "}
            also has a second search path that combines vector search and BM25 keyword search with rank fusion. This site
            doesn&apos;t use it.
          </p>
        </section>

        <Footer />
      </div>
    </main>
  );
}
