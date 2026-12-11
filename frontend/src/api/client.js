const BASE = import.meta.env.VITE_API_URL || "/api";
const AGENT_KEY = "agentSession";
const USER_KEY = "userSession";

export class ApiError extends Error {
  constructor(message, status, data = {}) {
    super(message);
    this.status = status;
    this.data = data;   // the server's full reply, e.g. {verify_required, email}
  }
}

function readJSON(store, key) {
  try { return JSON.parse(store.getItem(key)); } catch { return null; }
}
function removeKey(store, key) {
  try { store.removeItem(key); } catch { /* storage blocked */ }
}

// ---- agent session (sessionStorage: cleared when the tab closes) ----------
let onAgentLogout = () => {};

export const session = {
  get: () => readJSON(sessionStorage, AGENT_KEY),
  set(value) {
    try { sessionStorage.setItem(AGENT_KEY, JSON.stringify(value)); } catch { /* storage blocked */ }
  },
  clear: () => removeKey(sessionStorage, AGENT_KEY),
  onLogout(fn) { onAgentLogout = fn; },
};

// ---- user account session ----------------------------------------------------
// "Keep me signed in" keeps it in localStorage (survives closing the browser);
// otherwise sessionStorage (gone when the tab closes).
let onUserLogout = () => {};

export const userSession = {
  get: () => readJSON(localStorage, USER_KEY) || readJSON(sessionStorage, USER_KEY),
  set(value, remember) {
    this.clear();
    try {
      (remember ? localStorage : sessionStorage).setItem(USER_KEY, JSON.stringify(value));
    } catch { /* storage blocked: signed in for this page only */ }
  },
  /** Update the stored user (e.g. a new token) wherever it's kept. */
  update(value) {
    for (const store of [localStorage, sessionStorage]) {
      if (readJSON(store, USER_KEY)) {
        try { store.setItem(USER_KEY, JSON.stringify(value)); } catch { /* blocked */ }
      }
    }
  },
  clear() {
    removeKey(localStorage, USER_KEY);
    removeKey(sessionStorage, USER_KEY);
  },
  onLogout(fn) { onUserLogout = fn; },
};

async function request(path, { method = "GET", body, headers = {}, raw = false,
  keepalive = false } = {}) {
  const isForm = body instanceof FormData;
  const res = await fetch(`${BASE}${path}`, {
    method,
    keepalive,   // lets a request finish while the page is closing
    // For FormData the browser sets the multipart Content-Type (with boundary) itself.
    headers: isForm || !body ? headers : { "Content-Type": "application/json", ...headers },
    body: isForm ? body : body ? JSON.stringify(body) : undefined,
  });
  if (raw && res.ok) return res;
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(data.error || `Request failed (${res.status})`, res.status, data);
  return data;
}

/**
 * Request for the Agent tools. Uses the shared agent login if there is one, otherwise
 * the signed-in account (admins and people a super admin gave access to).
 */
async function agentRequest(path, options = {}) {
  const token = session.get()?.token;
  if (!token && userSession.get()?.token) return userRequest(path, options);
  try {
    return await request(path, {
      ...options, headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
  } catch (err) {
    if (err.status === 401) {
      session.clear();
      onAgentLogout();
    }
    throw err;
  }
}

/** Request made as the signed-in user; a 401 means sign in again. */
async function userRequest(path, options = {}) {
  const token = userSession.get()?.token;
  try {
    return await request(path, {
      ...options, headers: { ...(options.headers || {}), ...(token ? { "X-User-Token": token } : {}) },
    });
  } catch (err) {
    if (err.status === 401) {
      userSession.clear();
      onUserLogout();
    }
    throw err;
  }
}

const asCustomer = (token) => ({ "X-Conversation-Token": token });

const ticketQuery = (filters) => {
  const q = new URLSearchParams(Object.entries(filters).filter(([, v]) => v));
  return q.toString() ? `?${q}` : "";
};

/** Save a blob as a file in the browser's Downloads. */
function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

/** Fetch a file the server makes and save it under the name the server gives it.
 * token: the chat's token, or null to use the signed-in account (Library). */
async function download(path, token, fallbackName) {
  const res = token ? await request(path, { headers: asCustomer(token), raw: true })
    : await userRequest(path, { raw: true });
  const disposition = res.headers.get("Content-Disposition") || "";
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const plain = disposition.match(/filename="?([^";]+)"?/i)?.[1];
  saveBlob(await res.blob(), (encoded && decodeURIComponent(encoded)) || plain || fallbackName);
}

/** The per-message switches, as the server reads them. */
const toolFields = ({ webSearch = false, thinkHarder = false } = {}) =>
  ({ web_search: Boolean(webSearch), think_harder: Boolean(thinkHarder) });

/** A message with files, as a form. */
function formWith(content, mode, tools, files) {
  const body = new FormData();
  body.append("content", content);
  body.append("mode", mode);
  Object.entries(toolFields(tools)).forEach(([k, v]) => body.append(k, v ? "true" : "false"));
  files.forEach((f) => body.append("files", f, f.name));
  return body;
}

export const api = {
  health: () => request("/health"),
  config: () => request("/config"),   // help desk contact, email set up, login required

  // user accounts
  register: (name, email, password) =>
    request("/users/register", { method: "POST", body: { name, email, password } }),
  userLogin: (email, password) =>
    request("/users/login", { method: "POST", body: { email, password } }),
  me: () => userRequest("/users/me"),
  forgotPassword: (email) =>
    request("/users/forgot-password", { method: "POST", body: { email } }),
  resetPassword: (email, code, password) =>
    request("/users/reset-password", { method: "POST", body: { email, code, password } }),
  /** Confirm the email with the emailed code; returns {token, user}. */
  /** Second step of signing in: the code emailed after the right password. */
  loginCode: (email, code) =>
    request("/users/login-code", { method: "POST", body: { email, code } }),
  verifyEmail: (email, code) =>
    request("/users/verify-email", { method: "POST", body: { email, code } }),
  resendVerification: (email) =>
    request("/users/resend-verification", { method: "POST", body: { email } }),
  myChats: () => userRequest("/users/me/conversations"),

  // super admins: who may see the Agent tools
  listAccess: () => userRequest("/access"),
  grantAccess: (email) => userRequest("/access", { method: "POST", body: { email } }),
  /** Suspend (true) or restore (false) someone's access without removing them. */
  suspendAccess: (email, suspended) =>
    userRequest(`/access/${encodeURIComponent(email)}`, { method: "PATCH", body: { suspended } }),
  revokeAccess: (email) =>
    userRequest(`/access/${encodeURIComponent(email)}`, { method: "DELETE" }),
  claimChats: (tokens) =>
    userRequest("/users/me/claim-chats", { method: "POST", body: { tokens } }),

  // chats (each chat also has its own access token)
  createConversation: (customer_name = "Guest", mode = "service", temporary = false) =>
    userRequest("/conversations", { method: "POST", body: { customer_name, mode, temporary } }),
  getConversation: (id, token) =>
    request(`/conversations/${id}`, { headers: asCustomer(token) }),
  deleteConversation: (id, token, { keepalive = false } = {}) =>
    request(`/conversations/${id}`, { method: "DELETE", headers: asCustomer(token), keepalive }),
  /** Rename ({title}), pin ({pinned}) or move into a project ({project_id}, null = none). */
  updateConversation: (id, token, changes) =>
    request(`/conversations/${id}`, { method: "PATCH", body: changes, headers: asCustomer(token) }),
  /** Create or update the public read-only link. */
  shareConversation: (id, token) =>
    request(`/conversations/${id}/share`, { method: "POST", headers: asCustomer(token) }),
  unshareConversation: (id, token) =>
    request(`/conversations/${id}/share`, { method: "DELETE", headers: asCustomer(token) }),
  getShared: (shareId) => request(`/conversations/shared/${encodeURIComponent(shareId)}`),
  /** tools: { webSearch, thinkHarder } switched on for this message. */
  sendMessage: (id, token, content, files = [], mode = "service", tools = {}) => {
    let body = { content, mode, ...toolFields(tools) };
    if (files.length) {
      body = formWith(content, mode, tools, files);
    }
    return request(`/conversations/${id}/messages`,
      { method: "POST", body, headers: asCustomer(token) });
  },
  /**
   * Send a message and get the answer while it's being written. onEvent receives
   * {type: "start", user_message}, {type: "delta", text} and {type: "reset"}; the
   * promise resolves with the final {type: "done", reply, conversation, ticket, ...}.
   */
  sendMessageStream: async (id, token, content, files = [], mode = "service", tools = {},
    onEvent = () => {}) => {
    const headers = asCustomer(token);
    let body;
    if (files.length) {
      body = formWith(content, mode, tools, files);
    } else {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify({ content, mode, ...toolFields(tools) });
    }
    const res = await fetch(`${BASE}/conversations/${id}/messages?stream=1`,
      { method: "POST", headers, body });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new ApiError(data.error || `Request failed (${res.status})`, res.status);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let final = null;
    for (;;) {
      const { value, done } = await reader.read();
      if (value) buffer += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (!line) continue;
        const event = JSON.parse(line);
        if (event.type === "error") throw new ApiError(event.error, 500);
        if (event.type === "done") final = event;
        else onEvent(event);
      }
      if (done) break;
    }
    if (!final) throw new ApiError("The answer was cut off. Please try again.", 0);
    return final;
  },
  /** Replace the latest assistant reply with a new answer. */
  regenerate: (id, token, messageId, mode, tools = {}) =>
    request(`/conversations/${id}/messages/${messageId}/regenerate`,
      { method: "POST", body: { mode, ...toolFields(tools) }, headers: asCustomer(token) }),
  /** Change one of your messages; the replies after it are replaced by a new answer. */
  editMessage: (id, token, messageId, content, mode, tools = {}) =>
    request(`/conversations/${id}/messages/${messageId}`,
      { method: "PATCH", body: { content, mode, ...toolFields(tools) }, headers: asCustomer(token) }),

  // projects (folders of chats; need an account)
  listProjects: () => userRequest("/projects"),
  createProject: (name) => userRequest("/projects", { method: "POST", body: { name } }),
  renameProject: (id, name) => userRequest(`/projects/${id}`, { method: "PATCH", body: { name } }),
  deleteProject: (id) => userRequest(`/projects/${id}`, { method: "DELETE" }),
  /** Fetch an uploaded file as a Blob (the token can't go on an <img src>). */
  /** Download an answer as pdf, docx, xlsx, md or txt. */
  exportMessage: (convId, messageId, token, format) =>
    download(`/conversations/${convId}/messages/${messageId}/export?format=${format}`, token,
      `answer.${format}`),
  /** Download an uploaded file converted to another format. */
  convertAttachment: (attachmentId, token, format) =>
    download(`/attachments/${attachmentId}/convert?format=${format}`, token, `file.${format}`),
  /** Download a file from the Library (as its owner) under its own name. */
  downloadFile: (attachmentId, filename) => download(`/attachments/${attachmentId}`, null, filename),
  /** Convert a Library file, as its owner. */
  convertFile: (attachmentId, format) =>
    download(`/attachments/${attachmentId}/convert?format=${format}`, null, `file.${format}`),
  /** A Library image as a blob, for its thumbnail. */
  fileBlob: async (attachmentId) =>
    (await userRequest(`/attachments/${attachmentId}`, { raw: true })).blob(),

  // search, library and plugins (signed-in users)
  searchChats: (q) => userRequest(`/users/me/search?q=${encodeURIComponent(q)}`),
  myFiles: (kind = "all", q = "") =>
    userRequest(`/users/me/files?kind=${kind}&q=${encodeURIComponent(q)}`),
  listPlugins: () => userRequest("/plugins"),
  listScheduled: () => userRequest("/scheduled"),
  createScheduled: (task) => userRequest("/scheduled", { method: "POST", body: task }),
  updateScheduled: (id, changes) => userRequest(`/scheduled/${id}`, { method: "PATCH", body: changes }),
  deleteScheduled: (id) => userRequest(`/scheduled/${id}`, { method: "DELETE" }),
  runScheduled: (id) => userRequest(`/scheduled/${id}/run`, { method: "POST" }),
  /** Returns {plugins, user}. */
  setPlugin: (id, enabled) => userRequest(`/plugins/${id}`, { method: "PATCH", body: { enabled } }),

  attachmentBlob: async (attachmentId, token) => {
    const res = await request(`/attachments/${attachmentId}`,
      { headers: asCustomer(token), raw: true });
    return res.blob();
  },

  // agent (support staff)
  login: (username, password) =>
    request("/auth/login", { method: "POST", body: { username, password } }),
  /** Super admins only: email a reset code for the agent login to AGENT_EMAIL. */
  agentForgotPassword: () =>
    userRequest("/auth/forgot-password", { method: "POST", body: {} }),
  /** Super admins only: new agent password with the emailed code. */
  agentResetPassword: (code, password) =>
    userRequest("/auth/reset-password", { method: "POST", body: { code, password } }),
  /** filters: { status, module, priority, assignee, q, from, to } (empty ones left out). */
  listTickets: (filters = {}) => agentRequest(`/tickets${ticketQuery(filters)}`),
  exportTickets: async (filters = {}) => {
    const res = await agentRequest(`/tickets${ticketQuery({ ...filters, format: "xlsx" })}`, { raw: true });
    const name = /filename="?([^";]+)/.exec(res.headers.get("Content-Disposition") || "")?.[1];
    saveBlob(await res.blob(), name || "tickets.xlsx");
  },
  getTicket: (id) => agentRequest(`/tickets/${id}`),
  updateTicket: (id, changes) =>
    agentRequest(`/tickets/${id}`, { method: "PATCH", body: changes }),
  ticketStaff: () => agentRequest("/tickets/staff"),
  ticketCounts: () => agentRequest("/tickets/counts"),
  replyToTicket: (id, text) => agentRequest(`/tickets/${id}/reply`, { method: "POST", body: { text } }),
  draftTicketReply: (id) => agentRequest(`/tickets/${id}/draft`, { method: "POST" }),
  addTicketNote: (id, text) => agentRequest(`/tickets/${id}/notes`, { method: "POST", body: { text } }),
  deleteTicketNote: (id, noteId) =>
    agentRequest(`/tickets/${id}/notes/${noteId}`, { method: "DELETE" }),
  analytics: () => agentRequest("/analytics"),
  // help articles (the knowledge base the Service and Sales modes answer from)
  listArticles: (module) => request(`/faqs${module ? `?module=${module}` : ""}`),
  createArticle: (article) => agentRequest("/faqs", { method: "POST", body: article }),
  updateArticle: (id, changes) => agentRequest(`/faqs/${id}`, { method: "PATCH", body: changes }),
  deleteArticle: (id) => agentRequest(`/faqs/${id}`, { method: "DELETE" }),
  /** Thumbs up / down on a reply; rating null clears it. */
  rateMessage: (convId, token, messageId, rating) =>
    request(`/conversations/${convId}/messages/${messageId}/rating`,
      { method: "PUT", body: { rating }, headers: asCustomer(token) }),
};
