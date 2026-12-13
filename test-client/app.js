"use strict";

const $ = (id) => document.getElementById(id);

// Tokens are kept in memory only, so reloading the page signs you out.
let session = null;

// ---------- Calling the gateway ----------

async function call(method, path, { token, body, url, headers = {} } = {}) {
  const request = { method, headers: { "X-Request-ID": crypto.randomUUID(), ...headers } };
  if (token) request.headers.Authorization = `Bearer ${token}`;
  if (body) {
    request.headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(body);
  }
  const started = performance.now();
  const response = await fetch(url ?? $("gateway").value + path, request);
  const text = await response.text();
  let data = null;
  try { data = JSON.parse(text); } catch { /* empty or not JSON */ }
  return {
    method, path, text, data,
    status: response.status,
    milliseconds: Math.round(performance.now() - started),
    header: (name) => response.headers.get(name),
  };
}

const callPartner = (apiKey) =>
  call("GET", "/partner/v1/catalog", {
    url: "/partner-catalog",
    headers: apiKey ? { apikey: apiKey } : {},
  });

const login = (username, password) =>
  call("POST", "/api/v1/auth/login", { body: { username, password } });

const refresh = (refreshToken) =>
  call("POST", "/api/v1/auth/refresh", { body: { refresh_token: refreshToken } });

const logout = (refreshToken) =>
  call("POST", "/api/v1/auth/logout", { body: { refresh_token: refreshToken } });

// ---------- Showing results ----------

function withoutTokens(data) {
  // Keep full tokens off the screen, where they end up in screenshots.
  return JSON.stringify(data, (key, value) =>
    /_token$/.test(key) ? `${value.slice(0, 12)}… (${value.length} characters)` : value, 2);
}

function show(result) {
  $("request-line").textContent = `${result.method} ${result.path}`;
  const details = [
    ["Status", result.status, result.status < 400 ? "good" : "bad"],
    ["Time", `${result.milliseconds} ms`],
    ["Request ID", result.header("X-Request-ID")],
    ["Rate limit", result.header("RateLimit-Limit")
      && `${result.header("RateLimit-Remaining")} of ${result.header("RateLimit-Limit")} left this minute`],
    ["Retry after", result.header("Retry-After") && `${result.header("Retry-After")} s`],
  ];
  $("details").replaceChildren(...details.filter(([, value]) => value).flatMap(([name, value, style]) => {
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = name;
    description.textContent = value;
    if (style) description.className = style;
    return [term, description];
  }));
  $("body").textContent = result.data ? withoutTokens(result.data) : result.text || "(empty)";
}

function showFailure(path) {
  $("request-line").textContent = `${path}: no response`;
  $("details").replaceChildren();
  $("body").textContent = "The browser could not read a response from the gateway.\n\n"
    + "- Is the stack running? Check with: docker compose ps\n"
    + "- Using HTTPS? Accept the certificate first, using the link at the top.\n"
    + "- Is http://localhost:5173 listed in CORS_ORIGINS in .env?";
}

function setSession(tokens) {
  session = tokens && {
    access: tokens.access_token,
    refresh: tokens.refresh_token,
    expiresAt: Date.now() + tokens.expires_in * 1000,
  };
  $("refresh").disabled = $("logout").disabled = !session;
  updateSessionText();
}

function updateSessionText() {
  if (!session) {
    $("session").textContent = "Not signed in";
    return;
  }
  const seconds = Math.round((session.expiresAt - Date.now()) / 1000);
  $("session").textContent = seconds > 60
    ? `Signed in. Access token valid for ${Math.floor(seconds / 60)} more min.`
    : seconds > 0 ? "Signed in. Access token expires in less than a minute."
      : "Access token expired. Refresh it or sign in again.";
}
setInterval(updateSessionText, 5000);

// Disable the control while its call runs, and explain network failures.
async function run(control, path, action) {
  control.disabled = true;
  try {
    await action();
  } catch (error) {
    console.error(error);
    showFailure(path);
  } finally {
    control.disabled = false;
    $("refresh").disabled = $("logout").disabled = !session;
  }
}

// ---------- Manual calls ----------

$("login").addEventListener("submit", (event) => {
  event.preventDefault();
  run(event.submitter, "/api/v1/auth/login", async () => {
    const result = await login($("username").value, $("password").value);
    show(result);
    if (result.status === 200) setSession(result.data);
  });
});

$("refresh").addEventListener("click", (event) =>
  run(event.target, "/api/v1/auth/refresh", async () => {
    const result = await refresh(session.refresh);
    show(result);
    if (result.status === 200) setSession(result.data);
    if (result.status === 401) setSession(null);
  }));

$("logout").addEventListener("click", (event) =>
  run(event.target, "/api/v1/auth/logout", async () => {
    const result = await logout(session.refresh);
    show(result);
    if (result.status === 204) setSession(null);
  }));

$("calls").addEventListener("click", (event) => {
  const path = event.target.dataset.path;
  if (path) run(event.target, path, async () => show(await call("GET", path, { token: session?.access })));
});

$("partner").addEventListener("click", (event) =>
  run(event.target, "/partner/v1/catalog", async () => show(await callPartner($("api-key").value))));

$("gateway").addEventListener("change", () => {
  $("https-hint").hidden = !$("gateway").value.startsWith("https");
});

// ---------- Automatic checks ----------

// Each check returns the result to judge. Later checks use earlier sign-ins.
const CHECKS = [
  ["Gateway is healthy", 200, () => call("GET", "/health")],
  ["Profile is refused without a token", 401, () => call("GET", "/api/v1/users/me")],
  ["Sign-in with a wrong password is refused", 401, () => login($("username").value, "wrong-password")],
  ["Sign-in works", 200, async () => {
    const result = await login($("username").value, $("password").value);
    if (result.status === 200) setSession(result.data);
    return result;
  }],
  ["Profile", 200, () => call("GET", "/api/v1/users/me", { token: session?.access })],
  ["User list", 200, () => call("GET", "/api/v1/users", { token: session?.access })],
  ["Product list", 200, () => call("GET", "/api/v1/products", { token: session?.access })],
  ["An altered token is refused", 401, () => {
    const [header, payload, signature] = (session?.access ?? "a.b.c").split(".");
    const altered = [header, payload, signature.split("").reverse().join("")].join(".");
    return call("GET", "/api/v1/users/me", { token: altered });
  }],
  ["Internal metrics are not exposed", 404, () => call("GET", "/api/v1/users/metrics", { token: session?.access })],
  ["Partner catalog with API key", 200, () => callPartner($("api-key").value)],
  ["Partner catalog without API key is refused", 401, () => callPartner("")],
  ["Token refresh", 200, async (memory) => {
    memory.spent = session?.refresh ?? "none";
    const result = await refresh(memory.spent);
    if (result.status === 200) setSession(result.data);
    return result;
  }],
  ["A used refresh token is refused", 401, (memory) => refresh(memory.spent)],
  ["That reuse also ended the session", 401, async () => {
    const result = await refresh(session?.refresh ?? "none");
    setSession(null);
    return result;
  }],
];

function addCheck(name, passed, note) {
  const item = document.createElement("li");
  const verdict = document.createElement("span");
  const text = document.createElement("span");
  const small = document.createElement("small");
  verdict.textContent = passed ? "Pass" : "Fail";
  verdict.className = passed ? "good" : "bad";
  small.textContent = note;
  text.append(name, small);
  item.append(verdict, text);
  $("checks").append(item);
}

function startChecks(message) {
  $("checks").replaceChildren();
  $("summary").className = "";
  $("summary").textContent = message;
}

function finishChecks(passed, message) {
  $("summary").className = passed ? "good" : "bad";
  $("summary").textContent = message;
}

$("run-checks").addEventListener("click", (event) =>
  run(event.target, "Checks", async () => {
    startChecks("Running…");
    const memory = {};
    let failures = 0;
    let limited = false;
    for (const [name, expected, action] of CHECKS) {
      let passed = false;
      let note;
      try {
        const result = await action(memory);
        passed = result.status === expected;
        limited ||= result.status === 429;
        note = `${result.method} ${result.path} returned ${result.status}`
          + (passed ? `, ${result.milliseconds} ms` : `, expected ${expected}`);
      } catch {
        note = "No response from the gateway";
      }
      if (!passed) failures += 1;
      addCheck(name, passed, note);
    }
    const hint = limited ? " The rate limit was reached; wait a minute and try again." : "";
    finishChecks(!failures, failures
      ? `${failures} of ${CHECKS.length} checks failed.${hint}`
      : `All ${CHECKS.length} checks passed`);
  }));

$("run-limit").addEventListener("click", (event) =>
  run(event.target, "/api/v1/auth/login", async () => {
    startChecks("Sending login requests…");
    // An empty body is rejected before any password check, so no account is locked.
    for (let sent = 1; sent <= 200; sent += 1) {
      const result = await call("POST", "/api/v1/auth/login", { body: {} });
      if (result.status === 429) {
        show(result);
        addCheck("Too many logins are refused", true,
          `Blocked at request ${sent}. Logins work again in ${result.header("Retry-After")} s.`);
        finishChecks(true, "Rate limit works");
        return;
      }
    }
    addCheck("Too many logins are refused", false, "200 requests were accepted. Is Redis running?");
    finishChecks(false, "Rate limit did not trigger");
  }));

// ---------- Start ----------

fetch("/config.json").then((response) => response.json()).then((config) => {
  $("username").value = config.username;
  $("password").value = config.password;
  $("api-key").value = config.apiKey;
});
