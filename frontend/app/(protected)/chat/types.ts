export interface Source {
  chunk_id: string;
  doc_name: string;
  excerpt: string;
  /** Missing in answers saved before documents could be opened. */
  document_id?: string | null;
  /** The query behind a number that was calculated from a spreadsheet. */
  sql?: string | null;
}

export type ChatRole = "user" | "assistant";

export type UploadStatus = "uploading" | "syncing" | "success" | "duplicate" | "error";

export interface UploadState {
  fileName: string;
  status: UploadStatus;
  /** Set once the file is stored. */
  documentId?: string;
  progress?: number;
  message?: string;
  /** What "Retry" repeats after an error; unset when retrying can't help. */
  retryStep?: "upload" | "index";
}

export interface Message {
  id: string;
  role: ChatRole;
  content: string;
  sources?: Source[];
  isError?: boolean;
  /** Why the answer is missing or incomplete. */
  notice?: string;
  /** The question to send again; set only when the answer failed or was stopped. */
  retryQuery?: string;
  /** No passage in the documents matched the question. */
  notFound?: boolean;
  /** The ticket this reply drafted. */
  ticketId?: string;
  upload?: UploadState;
  runId?: string;
  feedback?: "up" | "down";
}
