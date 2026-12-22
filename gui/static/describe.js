// What a server's status says, in words: used by the home page and the server's own page.

import { ago, el } from "./helpers.js";
import { busyJob, state } from "./state.js";

const STATE_TEXT = {
  running: "Running",
  starting: "Starting",
  restarting: "Restarting",
  unhealthy: "Not answering",
  crashed: "Crashed",
  stopped: "Stopped",
};

export function isUp(server) {
  return ["running", "starting", "unhealthy", "restarting"].includes(
    server.state,
  );
}

export function pill(server) {
  const job = busyJob(server.name);
  if (job) return el("span", { class: "pill state-busy" }, `${job.title}…`);
  return el(
    "span",
    { class: `pill state-${server.state}` },
    STATE_TEXT[server.state] || server.state,
  );
}

export function address(server) {
  const lan = state?.pc?.lan;
  const port = server.game_port;
  if (server.bind_address === "0.0.0.0" && lan)
    return `localhost:${port} · ${lan}:${port}`;
  return `${server.bind_address === "0.0.0.0" ? "localhost" : server.bind_address}:${port}`;
}

export function playersText(server) {
  if (!isUp(server)) return "–";
  if (server.players === null || server.players === undefined) {
    return server.state === "starting" ? "starting…" : "can't ask";
  }
  return `${server.players} / ${server.max_players}`;
}

export function lastBackup(server) {
  const backups = server.backups || {};
  let best = null;
  for (const kind of ["auto", "manual", "shutdown", "prerestore"]) {
    const b = backups[kind];
    if (b?.newest_time && (!best || b.newest_time > best.time))
      best = { kind, time: b.newest_time };
  }
  return best ? `${ago(best.time)} (${best.kind})` : "none yet";
}

// outsideLines: what the last check from the internet found, as a list of nodes.
export function outsideLines(server, { short = false } = {}) {
  if (!server.public) return ["this PC only (BIND_ADDRESS 127.0.0.1)"];
  const { checking, last } = server.outside || {};
  if (checking) return ["checking from the internet…"];
  if (!last)
    return [isUp(server) ? "not checked yet" : "checked when it's running"];
  const when = ago(new Date(last.checked * 1000).toISOString());
  const lines = [];
  if (last.error) {
    lines.push(
      el("span", { class: "bad-text" }, `Could not check: ${last.error}`),
    );
  } else if (last.online) {
    lines.push(
      el("strong", { class: "ok-text" }, "Reachable from the internet"),
      short
        ? ` · ${when}`
        : ` at ${last.address} · ${last.version || "?"} · ${last.players ?? "?"} / ${last.max_players ?? "?"} players · checked ${when}`,
    );
  } else {
    lines.push(
      el("strong", { class: "bad-text" }, "Not reachable from the internet"),
      short ? ` · ${when}` : ` at ${last.address} · checked ${when}`,
    );
    if (!short)
      lines.push(
        el(
          "p",
          { class: "muted" },
          `Forward TCP port ${last.port} on your router to this PC (${state?.pc?.lan || "its network address"}). If it was stopped or still starting at that time, check again now it's running.`,
        ),
      );
  }
  if (last.measured && !short)
    lines.push(
      el(
        "p",
        { class: "muted" },
        `The status service gave its saved result from ${ago(new Date(last.measured * 1000).toISOString())}; it keeps results a few minutes.`,
      ),
    );
  if (last.dns_missing)
    lines.push(
      el(
        "p",
        { class: "warn-text" },
        `${last.hostname} doesn't point anywhere (no DNS record found).`,
      ),
    );
  else if (last.dns_mismatch)
    lines.push(
      el(
        "p",
        { class: "warn-text" },
        `${last.hostname} points to ${last.dns_ips.join(", ")}, but this network's public IP is ${last.public_ip}: the DNS updater (scripts/dns-updater.sh) may not have caught up.`,
      ),
    );
  return lines;
}
