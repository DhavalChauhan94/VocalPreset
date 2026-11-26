// One place for every server call: versioned base path, CSRF header, readable errors.
export const API = "/api/v1";

export class ApiError extends Error {
  constructor(status, detail) {
    const msg = typeof detail === "string" ? detail : detail?.message || "Something went wrong.";
    super(msg);
    this.status = status;
    this.code = typeof detail === "object" ? detail?.code : undefined;
    this.detail = detail;
  }
}

const csrf = () => {
  const m = document.cookie.match(/(?:^|;\s*)(?:__Host-)?vp_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
};

export async function api(path, { method = "GET", json, form } = {}) {
  const headers = {};
  let body;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  if (form) body = form;
  if (method !== "GET") headers["X-CSRF-Token"] = csrf();
  let r;
  try {
    r = await fetch(API + path, { method, headers, body, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "Can't reach the VocalPreset server. Check your connection and try again.");
  }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) throw new ApiError(r.status, data?.detail ?? `Request failed (${r.status})`);
  return data;
}

export const rupees = (paise) => `₹${(paise / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
