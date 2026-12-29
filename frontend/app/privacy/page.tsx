import type { Metadata } from "next";
import { Footer } from "../components/Footer";

export const metadata: Metadata = { title: "Privacy" };

const services = [
  { name: "Amazon Web Services", use: "stores documents, chats and accounts, searches documents, and sends invite emails" },
  { name: "OpenAI", use: "receives your question, recent chat messages and the matching passages to write the answer" },
  { name: "Cohere", use: "receives your question and the passages found, to put the best ones first" },
  { name: "Anthropic", use: "receives questions, answers and the passages used, to check the quality of answers" },
  { name: "LangSmith", use: "records questions, answers and passages so that errors, cost and quality can be reviewed" },
  { name: "Vercel and Railway", use: "host the website and its API" },
];

const HEADING = "mt-8 text-base font-semibold text-gray-900";
const TEXT = "mt-2 text-sm leading-relaxed text-gray-700";

export default function PrivacyPage() {
  return (
    <main className="min-h-0 w-full flex-1 overflow-y-auto">
      <div className="mx-auto max-w-2xl px-6 pt-10">
        <h1 className="text-2xl font-bold tracking-tight text-gray-900">Privacy</h1>
        <p className={TEXT}>What this app stores, who can see it, and which services receive it.</p>

        <h2 className={HEADING}>What is stored</h2>
        <p className={TEXT}>
          Your email address and workspace name, the documents uploaded to your workspace, your chats, any feedback you
          give on answers, and a log of admin actions such as uploads and invites. The demo needs no email address, but its chats are stored too.
        </p>

        <h2 className={HEADING}>Who can see it</h2>
        <p className={TEXT}>
          Workspaces can&apos;t open each other&apos;s documents. Admins see every document in their workspace; members see
          only documents shared with them. Admins can also see questions and answers from their workspace on the quality and
          error pages. The operator of this site can access stored data to run and fix the service.
        </p>

        <h2 className={HEADING}>Services that receive data</h2>
        <ul className="mt-2 list-disc space-y-1.5 pl-5 text-sm leading-relaxed text-gray-700">
          {services.map((service) => (
            <li key={service.name}>
              <span className="font-medium text-gray-900">{service.name}</span>: {service.use}.
            </li>
          ))}
        </ul>

        <h2 className={HEADING}>Cookies</h2>
        <p className={TEXT}>Only the cookies needed to keep you logged in. There are no advertising or tracking cookies.</p>

        <h2 className={HEADING}>Deleting data</h2>
        <p className={TEXT}>
          You can delete your chats, and admins can delete documents. A deleted document can&apos;t be used in new answers.
          Records already sent to the services above are kept for as long as those services keep them.
        </p>

        <Footer />
      </div>
    </main>
  );
}
