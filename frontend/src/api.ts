// Small fetch wrapper. In GCP, IAP signs people in and the dev header is
// ignored by the server. Locally (CT_DEV_AUTH=true) the user switcher picks
// the demo user sent in X-CT-Dev-User.

const DEV_KEY = "ct-dev-user";

export function devUser(): string {
  try {
    return localStorage.getItem(DEV_KEY) ?? "admin@demo.local";
  } catch {
    return "admin@demo.local";
  }
}

export function setDevUser(email: string) {
  try {
    localStorage.setItem(DEV_KEY, email);
  } catch {
    /* private mode: keep the default */
  }
}

// Demo mode in the cloud: the signed-in Admin acts as a demo person.
const ACT_KEY = "ct-act-as";

export function actAs(): string {
  try {
    return localStorage.getItem(ACT_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setActAs(email: string) {
  try {
    if (email) localStorage.setItem(ACT_KEY, email);
    else localStorage.removeItem(ACT_KEY);
  } catch {
    /* private mode: act as yourself */
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public errors: { field: string; message: string }[] = [],
  ) {
    super(message);
  }
}

type Options = { method?: string; body?: unknown; form?: FormData };

export async function api<T = unknown>(path: string, opts: Options = {}): Promise<T> {
  const headers: Record<string, string> = {
    "X-CT-Client": "web",
    "X-CT-Dev-User": devUser(),
  };
  const acting = actAs();
  if (acting) headers["X-CT-Act-As"] = acting;
  let body: BodyInit | undefined;
  if (opts.form) {
    body = opts.form;
  } else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, { method: opts.method ?? "GET", headers, body });
  const text = await resp.text();
  const data = text ? safeJson(text) : null;
  if (!resp.ok) {
    const d = (data ?? {}) as { code?: string; message?: string; errors?: ApiError["errors"] };
    throw new ApiError(resp.status, d.code ?? "error", d.message ?? resp.statusText, d.errors);
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** One plain sentence (or a few) for the person; never field codes. */
const GENERIC = new Set(["This is required.", "Choose one of the options."]);

export function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    const all = [...new Set(err.errors.map((e) => e.message))].filter((m) => m !== err.message);
    const details = all.filter((m) => !GENERIC.has(m));
    const pointer = all.length > details.length ? ["The red notes in the form show where."] : [];
    return [err.message, ...details, ...pointer].join(" ");
  }
  return err instanceof Error ? err.message : String(err);
}

/** Server problems per form field, to show under the right question. */
export function fieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (err instanceof ApiError) {
    for (const e of err.errors) {
      const key = e.field.split(".")[0];
      if (!key) continue;
      if (!out[key]) out[key] = e.message;
      else if (!out[key].includes(e.message)) out[key] = `${out[key]} ${e.message}`;
    }
  }
  return out;
}
