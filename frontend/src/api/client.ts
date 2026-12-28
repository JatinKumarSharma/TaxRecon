import type {
  ApiErrorPayload,
  IngestErrorDetails,
  ReconcileResult,
  ShowcaseMetrics,
} from "./types";

export class ApiError extends Error {
  code: string;
  details: IngestErrorDetails | null;
  requestId: string;
  status: number;

  constructor(
    message: string,
    status: number,
    code: string,
    details: IngestErrorDetails | null,
    requestId: string
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

async function readError(res: Response): Promise<ApiError> {
  let payload: unknown = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  const envelope = payload as { error?: ApiErrorPayload } | null;
  const err = envelope?.error;
  if (err && typeof err.message === "string") {
    return new ApiError(
      err.message,
      res.status,
      err.code || "http_error",
      (err.details as IngestErrorDetails | null | undefined) ?? null,
      err.request_id || ""
    );
  }
  return new ApiError(`Request failed with status ${res.status}`, res.status, "http_error", null, "");
}

async function readJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    throw await readError(res);
  }
  return (await res.json()) as T;
}

export async function getDemoRun(): Promise<ReconcileResult> {
  const res = await fetch("/api/v1/demo/run", { headers: { Accept: "application/json" } });
  return readJson<ReconcileResult>(res);
}

export async function getShowcaseMetrics(): Promise<ShowcaseMetrics> {
  const res = await fetch("/api/v1/showcase/metrics", { headers: { Accept: "application/json" } });
  return readJson<ShowcaseMetrics>(res);
}

export async function reconcileFiles(
  registerFile: File,
  gstr2bFile: File,
  period: string
): Promise<ReconcileResult> {
  const form = new FormData();
  form.append("register_file", registerFile);
  form.append("gstr2b", gstr2bFile);
  form.append("period", period);
  const res = await fetch("/api/v1/reconcile", { method: "POST", body: form });
  return readJson<ReconcileResult>(res);
}

export async function getDemoFile(kind: "register.csv" | "gstr2b.json"): Promise<File> {
  const res = await fetch(`/api/v1/demo/files/${kind}`);
  if (!res.ok) {
    throw await readError(res);
  }
  const blob = await res.blob();
  const isRegister = kind === "register.csv";
  return new File([blob], isRegister ? "taxrecon-demo-register.csv" : "taxrecon-demo-gstr2b.json", {
    type: isRegister ? "text/csv" : "application/json",
  });
}

export function demoFileUrl(kind: "register.csv" | "gstr2b.json"): string {
  return `/api/v1/demo/files/${kind}`;
}
