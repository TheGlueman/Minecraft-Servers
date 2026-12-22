// The last status the PC sent (every server and the PC itself), and the calls that fetch it
// and start things.

export let state = null;

// A time limit, or a request on a connection that died (a phone leaving Wi-Fi) would hang and
// the page would show old numbers without a word. Longer when the PC runs something for it.
export async function api(path, body) {
  const limit = body || path === "/api/instances" ? 45000 : 10000;
  const options = body
    ? {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Minecraft-GUI": "1" },
        body: JSON.stringify(body),
      }
    : {};
  options.signal = AbortSignal.timeout(limit);
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = { error: `HTTP ${response.status}` };
  }
  if (!response.ok) {
    const error = new Error(data.error || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

// redraw: what app.js gave to onRefresh, run after every try with whether it worked.
let redraw = () => {};

export function onRefresh(fn) {
  redraw = fn;
}

export async function refresh() {
  if (document.hidden) return; // A phone in a pocket: don't use its battery and data.
  const offline = document.getElementById("offline");
  let connected = true;
  try {
    state = await api("/api/state");
  } catch {
    // Keep the last state; the next poll tries again.
    connected = false;
  }
  offline.hidden = connected;
  redraw(connected);
}

export function busyJob(name) {
  return (state?.jobs || []).find((j) => j.server === name && !j.done) || null;
}

// withServer: run FN with the server's latest status (buttons outlive the poll they came from).
export function withServer(name, fn) {
  return () => {
    const server = state?.servers?.find((s) => s.name === name);
    if (server) fn(server);
  };
}
