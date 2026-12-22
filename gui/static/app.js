"use strict";

// The server page for docker.sh: polls /api/state, draws the cards or one server's page,
// and runs actions through the API (which runs docker.sh). No libraries.

const POLL_MS = 3000;
const HISTORY_MS = 10000;
const JOB_POLL_MS = 1000;
const LOG_LINES = 2000;
const HOUR = 3600;
const PHONE = window.matchMedia("(max-width: 640px)");

let state = null;
let route = null;
let historyData = null;
let historyTimer = null;
let log = null; // { name, source, ended }
const jobs = new Map(); // id -> { view, lines, collapsed, polling }

// ------------------------------------------------------------------ helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(
      child instanceof Node ? child : document.createTextNode(String(child)),
    );
  }
  return node;
}

// update: give CONTAINER these children, but only if they differ from what it shows.
// The page redraws every few seconds; replacing a button that hasn't changed would lose
// a click that lands mid-redraw (and the hover).
function update(container, ...children) {
  const next = el("div", {}, ...children);
  if (next.innerHTML !== container.innerHTML)
    container.replaceChildren(...next.childNodes);
}

// withServer: run FN with the server's latest status (buttons outlive the poll they came from).
function withServer(name, fn) {
  return () => {
    const server = state?.servers?.find((s) => s.name === name);
    if (server) fn(server);
  };
}

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs))
    node.setAttribute(key, value);
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(
      child instanceof Node ? child : document.createTextNode(String(child)),
    );
  }
  return node;
}

function bytes(value) {
  if (value === null || value === undefined) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = value;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${units[i]}`;
}

function percent(value) {
  return value === null || value === undefined
    ? "–"
    : `${value.toFixed(value < 10 ? 1 : 0)}%`;
}

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.max(0, Math.floor(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m`;
  return `${s}s`;
}

function ago(iso) {
  if (!iso) return "never";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  return `${duration(seconds)} ago`;
}

function bar(fraction) {
  const f = Math.max(0, Math.min(1, fraction || 0));
  const kind = f > 0.9 ? "bad" : f > 0.75 ? "warn" : "";
  return el(
    "div",
    { class: `bar ${kind}` },
    el("span", { style: `width:${(f * 100).toFixed(1)}%` }),
  );
}

// A time limit, or a request on a connection that died (a phone leaving Wi-Fi) would hang and
// the page would show old numbers without a word. Longer when the PC runs something for it.
async function api(path, body) {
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

function busyJob(name) {
  return (state?.jobs || []).find((j) => j.server === name && !j.done) || null;
}

const STATE_TEXT = {
  running: "Running",
  starting: "Starting",
  restarting: "Restarting",
  unhealthy: "Not answering",
  crashed: "Crashed",
  stopped: "Stopped",
};

function pill(server) {
  const job = busyJob(server.name);
  if (job) return el("span", { class: "pill state-busy" }, `${job.title}…`);
  return el(
    "span",
    { class: `pill state-${server.state}` },
    STATE_TEXT[server.state] || server.state,
  );
}

function isUp(server) {
  return ["running", "starting", "unhealthy", "restarting"].includes(
    server.state,
  );
}

function address(server) {
  const lan = state?.pc?.lan;
  const port = server.game_port;
  if (server.bind_address === "0.0.0.0" && lan)
    return `localhost:${port} · ${lan}:${port}`;
  return `${server.bind_address === "0.0.0.0" ? "localhost" : server.bind_address}:${port}`;
}

function playersText(server) {
  if (!isUp(server)) return "–";
  if (server.players === null || server.players === undefined) {
    return server.state === "starting" ? "starting…" : "can't ask";
  }
  return `${server.players} / ${server.max_players}`;
}

// ------------------------------------------------------------------ dialogs

function ask(title, text, okLabel = "OK", danger = false) {
  const dialog = document.getElementById("confirm");
  document.getElementById("confirm-title").textContent = title;
  document.getElementById("confirm-text").textContent = text;
  const ok = document.getElementById("confirm-ok");
  ok.textContent = okLabel;
  ok.className = `button ${danger ? "danger" : "primary"}`;
  ok.hidden = false;
  dialog.querySelector(".choices")?.remove();
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener(
      "close",
      () => resolve(dialog.returnValue === "ok"),
      { once: true },
    );
  });
}

// choose: a dialog with one button per choice; resolves to the chosen value or null.
function choose(title, text, choices) {
  const dialog = document.getElementById("confirm");
  document.getElementById("confirm-title").textContent = title;
  document.getElementById("confirm-text").textContent = text;
  document.getElementById("confirm-ok").hidden = true;
  dialog.querySelector(".choices")?.remove();
  const list = el(
    "div",
    { class: "choices" },
    choices.map((c) =>
      el(
        "button",
        {
          class: `button ${c.danger ? "danger" : ""}`,
          type: "submit",
          value: c.value,
        },
        el(
          "span",
          {},
          el("strong", {}, c.label),
          c.help ? el("br") : null,
          c.help ? el("small", {}, c.help) : null,
        ),
      ),
    ),
  );
  dialog.querySelector("p").after(list);
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener(
      "close",
      () =>
        resolve(
          dialog.returnValue && dialog.returnValue !== "cancel"
            ? dialog.returnValue
            : null,
        ),
      { once: true },
    );
  });
}

// ------------------------------------------------------------------ actions

async function runAction(name, action) {
  try {
    const job = await api(`/api/action/${encodeURIComponent(name)}`, {
      action,
    });
    addJob(job);
    await refresh();
  } catch (error) {
    alert(error.message);
  }
}

async function startServer(server) {
  await runAction(server.name, "start");
}

async function stopServer(server) {
  const online = server.players ? `${server.players} player(s) online. ` : "";
  const choice = await choose(
    `Stop ${server.name}?`,
    `${online}How should it stop?`,
    [
      {
        value: "stop",
        label: "Stop with a backup",
        help: "Warns players 10 seconds ahead if anyone is on, stops cleanly, then makes a full backup.",
      },
      {
        value: "stop-now",
        label: "Stop now, with a backup",
        help: "No warning to players.",
      },
      {
        value: "stop-no-backup",
        label: "Stop without a backup",
        help: "Warns players, stops cleanly, makes no backup.",
        danger: true,
      },
    ],
  );
  if (choice) await runAction(server.name, choice);
}

async function restartServer(server) {
  const ok = await ask(
    `Restart ${server.name}?`,
    "Warns players 10 seconds ahead if anyone is on, stops cleanly, makes a full backup, then starts it again.",
    "Restart",
  );
  if (ok) await runAction(server.name, "restart");
}

async function backupServer(server) {
  const ok = await ask(
    `Back up ${server.name} now?`,
    "A live backup: players stay on (the world isn't saved to disk while it copies).",
    "Back up",
  );
  if (ok) await runAction(server.name, "backup");
}

async function syncServer(server) {
  const ok = await ask(
    `Sync ${server.name}'s mods?`,
    "First shows what would change from its launcher profile (nothing is changed yet). You then choose whether to apply it.",
    "Show the plan",
  );
  if (ok) await runAction(server.name, "sync-plan");
}

const KIND_TEXT = {
  auto: "Automatic",
  manual: "Manual",
  shutdown: "Shutdown",
  prerestore: "Before a restore",
};

// restoreServer: pick a backup, then how; runs docker.sh NAME restore BACKUP [...].
function restoreServer(server) {
  const files = server.backups?.files || [];
  if (!files.length) {
    alert(`${server.name} has no backups yet.`);
    return;
  }
  const running = isUp(server);
  const dialog = document.getElementById("restore-dialog");
  const form = document.getElementById("restore-form");
  document.getElementById("restore-title").textContent =
    `Restore ${server.name} from a backup`;
  // update() goes through el(), which skips the null parts.
  update(
    document.getElementById("restore-text"),
    running
      ? el(
          "strong",
          { class: "warn-text" },
          `${server.name} is running${server.players ? ` with ${server.players} player(s) on` : ""}. `,
        )
      : null,
    running
      ? "It will be stopped (players get a 10-second warning), backed up as it is now, restored, and started again. "
      : "",
    "Its data/ folder becomes exactly what the backup holds; the mod jars, logs and cache stay as they are now. ",
    running
      ? "That backup is kept as “Before a restore”, so the restore can be undone."
      : "Backing up first keeps how it is now as “Before a restore”, so the restore can be undone.",
  );
  document.getElementById("restore-list").replaceChildren(
    ...files.map((file, i) =>
      el(
        "label",
        {},
        el("input", {
          type: "radio",
          name: "backup",
          value: file.name,
          checked: i === 0,
        }),
        el(
          "span",
          {},
          el("strong", {}, new Date(file.time).toLocaleString()),
          ` · ${KIND_TEXT[file.kind] || file.kind} · ${bytes(file.size)} · ${ago(file.time)}`,
          file.live
            ? el(
                "small",
                { class: "warn-text" },
                "Live backup: no Distant Horizons data. The current far terrain is kept, and may show newer land until players go near it.",
              )
            : null,
        ),
      ),
    ),
  );
  const startRow = document.getElementById("restore-start-row");
  startRow.hidden = running;
  form.elements.start.checked = false;
  document
    .getElementById("restore-buttons")
    .replaceChildren(
      el(
        "button",
        { class: "button", value: "cancel", type: "submit" },
        "Cancel",
      ),
      ...(running
        ? [
            el(
              "button",
              { class: "button danger", value: "backup", type: "submit" },
              "Stop, back up and restore",
            ),
          ]
        : [
            el(
              "button",
              { class: "button danger", value: "no-backup", type: "submit" },
              "Restore without a backup",
            ),
            el(
              "button",
              { class: "button primary", value: "backup", type: "submit" },
              "Back up now, then restore",
            ),
          ]),
    );
  dialog.returnValue = "";
  dialog.showModal();
  dialog.addEventListener(
    "close",
    async () => {
      const how = dialog.returnValue;
      if (how !== "backup" && how !== "no-backup") return;
      const backup = form.elements.backup.value;
      try {
        const job = await api(
          `/api/action/${encodeURIComponent(server.name)}`,
          {
            action: "restore",
            backup,
            no_backup: how === "no-backup",
            start: !running && form.elements.start.checked,
          },
        );
        addJob(job);
        await refresh();
      } catch (error) {
        alert(error.message);
      }
    },
    { once: true },
  );
}

// ------------------------------------------------------------------ the outside check

async function checkOutside(server) {
  try {
    await api(`/api/outside/${encodeURIComponent(server.name)}`, {});
    await refresh();
  } catch (error) {
    alert(error.message);
  }
}

// outsideLines: what the last check from the internet found, as a list of nodes.
function outsideLines(server, { short = false } = {}) {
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

function actionButtons(server, { compact = false } = {}) {
  const busy = Boolean(busyJob(server.name));
  const small = compact ? "small" : "";
  const buttons = [];
  if (isUp(server)) {
    buttons.push(
      el(
        "button",
        {
          class: `button ${small}`,
          disabled: busy,
          onclick: withServer(server.name, stopServer),
        },
        "Stop",
      ),
      el(
        "button",
        {
          class: `button ${small}`,
          disabled: busy,
          onclick: withServer(server.name, restartServer),
        },
        "Restart",
      ),
      el(
        "button",
        {
          class: `button ${small}`,
          disabled: busy,
          onclick: withServer(server.name, backupServer),
        },
        "Backup now",
      ),
    );
    if (!compact) buttons.push(restoreButton(server, busy, small));
  } else {
    buttons.push(
      el(
        "button",
        {
          class: `button primary ${small}`,
          disabled: busy,
          onclick: withServer(server.name, startServer),
        },
        "Start",
      ),
    );
    if (server.has_profile) {
      buttons.push(
        el(
          "button",
          {
            class: `button ${small}`,
            disabled: busy,
            onclick: withServer(server.name, syncServer),
          },
          "Sync mods",
        ),
      );
    }
    if (!compact) buttons.push(restoreButton(server, busy, small));
  }
  return el("div", { class: "actions" }, buttons);
}

function restoreButton(server, busy, small) {
  return el(
    "button",
    {
      class: `button ${small}`,
      disabled: busy || !server.backups?.files?.length,
      onclick: withServer(server.name, restoreServer),
    },
    "Restore…",
  );
}

// ------------------------------------------------------------------ jobs panel

function addJob(view) {
  if (jobs.has(view.id)) return;
  jobs.set(view.id, {
    view,
    lines: [],
    // On a phone the panel is a bar at the bottom: tap it to open.
    collapsed: PHONE.matches,
    polling: false,
    next: 0,
  });
  pollJob(view.id);
  drawJobs();
}

async function pollJob(id) {
  const job = jobs.get(id);
  if (!job || job.polling) return;
  job.polling = true;
  try {
    while (jobs.has(id)) {
      const view = await api(`/api/job/${id}?after=${job.next}`);
      job.lines.push(...view.lines);
      job.next = view.next;
      job.view = view;
      drawJobs();
      if (view.done) {
        // Something to read: why it failed, or the plan to agree to.
        if (view.returncode !== 0 || view.title === "Sync mods: plan")
          job.collapsed = false;
        drawJobs();
        refresh();
        break;
      }
      await new Promise((r) => setTimeout(r, JOB_POLL_MS));
    }
  } catch (error) {
    // No connection: refresh() starts this again. A job the page no longer knows was
    // started before the page was restarted: it carries on, but its output is lost.
    if (error.status === 404) {
      job.view = { ...job.view, done: true, cancellable: false, lost: true };
      job.lines.push(
        "(The page was restarted, so the rest of the output is lost. The action itself carries on.)",
      );
      drawJobs();
    }
  } finally {
    job.polling = false;
  }
}

function jobStatus(view) {
  if (!view.done) return el("span", { class: "pill state-busy" }, "Running");
  if (view.lost)
    return el("span", { class: "pill state-stopped" }, "Lost track");
  if (view.returncode === 0)
    return el("span", { class: "pill state-running" }, "Done");
  return el(
    "span",
    { class: "pill state-crashed" },
    `Failed (${view.returncode})`,
  );
}

function jobButtons(id, job) {
  const { view } = job;
  const buttons = [];
  if (view.cancellable) {
    buttons.push(
      el(
        "button",
        {
          class: "button danger",
          onclick: () => api(`/api/cancel/${id}`, {}).catch(() => {}),
        },
        "Cancel the shutdown",
      ),
    );
  }
  const planReady =
    view.done &&
    view.returncode === 0 &&
    view.title === "Sync mods: plan" &&
    !job.lines.some((l) => l.startsWith("Nothing to do"));
  if (planReady) {
    buttons.push(
      el(
        "button",
        {
          class: "button primary",
          onclick: async () => {
            const ok = await ask(
              `Apply this plan to ${view.server}?`,
              "The current mods and configs are backed up first. The plan is worked out again as it applies: the same as above, unless the launcher profile changed since.",
              "Apply",
            );
            if (ok) {
              jobs.delete(id);
              drawJobs();
              await runAction(view.server, "sync-apply");
            }
          },
        },
        "Apply this plan",
      ),
    );
  }
  return buttons;
}

// drawJobs: one box per job, kept between redraws (only the parts that changed are redrawn,
// so a click on Cancel always lands).
function drawJobs() {
  const panel = document.getElementById("jobs");
  for (const node of [...panel.children])
    if (!jobs.has(node.dataset.job)) node.remove();
  for (const [id, job] of jobs) {
    let node = panel.querySelector(`[data-job="${CSS.escape(id)}"]`);
    if (!node) {
      node = el(
        "div",
        { class: "job", "data-job": id },
        el(
          "div",
          {
            class: "job-head",
            onclick: (event) => {
              if (event.target.closest("button")) return;
              job.collapsed = !job.collapsed;
              drawJobs();
            },
          },
          el("span", { class: "status" }),
          el("strong", {}, `${job.view.server}: ${job.view.title}`),
          el("span", { class: "controls" }),
        ),
        el("pre", {}),
        el("div", { class: "job-extra" }),
      );
      panel.append(node);
    }
    const { view } = job;
    node.classList.toggle("collapsed", job.collapsed);
    update(node.querySelector(".status"), jobStatus(view));
    update(
      node.querySelector(".controls"),
      el(
        "button",
        {
          class: "button small",
          onclick: () => {
            job.collapsed = !job.collapsed;
            drawJobs();
          },
        },
        job.collapsed ? "Show" : "Hide",
      ),
      view.done
        ? el(
            "button",
            {
              class: "button small",
              onclick: () => {
                jobs.delete(id);
                drawJobs();
              },
            },
            "Close",
          )
        : null,
    );
    const pre = node.querySelector("pre");
    const text = job.lines.join("\n") || "…";
    if (pre.textContent !== text) {
      const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 30;
      pre.textContent = text;
      if (atBottom) pre.scrollTop = pre.scrollHeight;
    }
    const extra = node.querySelector(".job-extra");
    const buttons = jobButtons(id, job);
    update(extra, buttons);
    // The few seconds to cancel a shutdown in: shown even while the box is closed.
    extra.hidden = !buttons.length || (job.collapsed && !view.cancellable);
  }
}

// ------------------------------------------------------------------ PC strip

function drawPc() {
  const pc = state?.pc;
  const box = document.getElementById("pc");
  if (!pc || !pc.ram_total) {
    box.replaceChildren();
    return;
  }
  const item = (label, fraction, ...text) =>
    el(
      "div",
      { class: "pc-item" },
      el("span", { class: "label" }, label),
      bar(fraction),
      el("span", { class: "text" }, text),
    );
  // "of" the total: left out on a phone, where the bar shows it.
  const of = (total) => el("span", { class: "wide" }, ` / ${bytes(total)}`);
  const items = [
    item("CPU", (pc.cpu || 0) / 100, percent(pc.cpu)),
    item(
      "RAM",
      pc.ram_used / pc.ram_total,
      bytes(pc.ram_used),
      of(pc.ram_total),
    ),
  ];
  if (pc.swap_total) {
    items.push(
      item(
        "Swap",
        pc.swap_used / pc.swap_total,
        bytes(pc.swap_used),
        of(pc.swap_total),
      ),
    );
  }
  items.push(
    item(
      "Disk",
      1 - pc.disk_free / pc.disk_total,
      bytes(pc.disk_free),
      " free",
    ),
  );
  box.replaceChildren(...items);
}

// ------------------------------------------------------------------ home

function card(server) {
  const uptime =
    server.started && isUp(server)
      ? duration(Date.now() / 1000 - server.started)
      : "–";
  const ramText =
    server.mem !== null && server.mem !== undefined
      ? `${bytes(server.mem)} (heap ${server.ram_allocation})`
      : `heap ${server.ram_allocation}`;
  const memFraction =
    server.mem && server.ram_allocation_bytes
      ? server.mem / (server.ram_allocation_bytes * 1.5)
      : 0;
  return {
    head: [
      el(
        "h2",
        {},
        el(
          "a",
          { href: `#/server/${encodeURIComponent(server.name)}` },
          server.name,
        ),
      ),
      pill(server),
    ],
    facts: [
      el("dt", {}, "Version"),
      el("dd", {}, `Minecraft ${server.mc_version} · ${server.loader}`),
      el("dt", {}, "Players"),
      el(
        "dd",
        {},
        playersText(server),
        server.player_names?.length
          ? el(
              "span",
              { class: "muted" },
              ` · ${server.player_names.join(", ")}`,
            )
          : null,
      ),
      el("dt", {}, "CPU"),
      el("dd", {}, isUp(server) ? `${percent(server.cpu)} of the PC` : "–"),
      el("dt", {}, "RAM"),
      el("dd", {}, isUp(server) ? [ramText, bar(memFraction)] : ramText),
      el("dt", {}, "Uptime"),
      el(
        "dd",
        {},
        uptime,
        server.restarts
          ? el(
              "span",
              { class: "muted" },
              ` · ${server.restarts} crash restart(s)`,
            )
          : null,
      ),
      el("dt", {}, "Address"),
      el("dd", {}, address(server)),
      el("dt", {}, "Last backup"),
      el("dd", {}, lastBackup(server)),
      el("dt", {}, "Internet"),
      el("dd", {}, outsideLines(server, { short: true })),
    ],
    actions: [
      actionButtons(server, { compact: true }),
      el(
        "a",
        {
          href: `#/server/${encodeURIComponent(server.name)}`,
          class: "button small",
        },
        "Details",
      ),
    ],
  };
}

function lastBackup(server) {
  const backups = server.backups || {};
  let best = null;
  for (const kind of ["auto", "manual", "shutdown", "prerestore"]) {
    const b = backups[kind];
    if (b?.newest_time && (!best || b.newest_time > best.time))
      best = { kind, time: b.newest_time };
  }
  return best ? `${ago(best.time)} (${best.kind})` : "none yet";
}

function drawHome() {
  const main = document.getElementById("main");
  const servers = state?.servers || [];
  if (!servers.length) {
    main.replaceChildren(
      el(
        "div",
        { class: "empty" },
        state
          ? "No Docker servers yet. Make one with “New server”."
          : "Loading…",
      ),
    );
    return;
  }
  let cards = main.querySelector(".cards");
  const names = servers.map((s) => s.name).join("\n");
  if (!cards || cards.dataset.names !== names) {
    cards = el(
      "div",
      { class: "cards", "data-names": names },
      servers.map(() =>
        el(
          "article",
          { class: "card" },
          el("div", { class: "card-head" }),
          el("dl", { class: "facts" }),
          el("div", { class: "card-head" }),
        ),
      ),
    );
    main.replaceChildren(cards);
  }
  servers.forEach((server, i) => {
    const parts = card(server);
    const [head, facts, actions] = cards.children[i].children;
    update(head, parts.head);
    update(facts, parts.facts);
    update(actions, parts.actions);
  });
}

// ------------------------------------------------------------------ server page

function chart({ title, points, index, color, max, format, now }) {
  const width = 600;
  const height = 120;
  const start = now - HOUR;
  const values = points
    .map((p) => p[index])
    .filter((v) => v !== null && v !== undefined);
  const top = Math.max(max ?? 0, ...values, 1) * (max ? 1 : 1.15);
  const x = (t) => ((t - start) / HOUR) * width;
  const y = (v) => height - 4 - (v / top) * (height - 16);
  const segments = [];
  let current = [];
  for (const p of points) {
    const v = p[index];
    if (v === null || v === undefined || p[0] < start) {
      if (current.length) segments.push(current);
      current = [];
    } else {
      current.push([x(p[0]), y(v)]);
    }
  }
  if (current.length) segments.push(current);
  const shapes = [];
  for (const seg of segments) {
    const line = seg
      .map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`)
      .join(" ");
    if (seg.length > 1) {
      shapes.push(
        svg("polygon", {
          points: `${seg[0][0].toFixed(1)},${height} ${line} ${seg.at(-1)[0].toFixed(1)},${height}`,
          fill: color,
          "fill-opacity": "0.15",
        }),
      );
    }
    shapes.push(
      svg("polyline", {
        points: line,
        fill: "none",
        stroke: color,
        "stroke-width": "2",
        "vector-effect": "non-scaling-stroke",
      }),
    );
  }
  const levels = [0.5, 1].map((f) => top * f);
  const grid = levels.map((v) =>
    svg("line", {
      class: "grid",
      x1: 0,
      x2: width,
      y1: y(v),
      y2: y(v),
      "vector-effect": "non-scaling-stroke",
    }),
  );
  const latest = values.length ? format(values.at(-1)) : "–";
  return el(
    "div",
    { class: "chart" },
    el("h3", {}, title, el("span", {}, `now ${latest} · last hour`)),
    el(
      "div",
      { class: "plot" },
      svg(
        "svg",
        {
          viewBox: `0 0 ${width} ${height}`,
          preserveAspectRatio: "none",
          role: "img",
          "aria-label": `${title}, last hour`,
        },
        grid,
        shapes,
      ),
      // Beside the drawing, not in it: it is stretched to fit, which would squash text.
      levels.map((v) =>
        el(
          "span",
          { class: "axis", style: `top:${y(v).toFixed(0)}px` },
          format(v),
        ),
      ),
    ),
  );
}

function tile(label, value, sub) {
  return el(
    "div",
    { class: "tile" },
    el("div", { class: "label" }, label),
    el("div", { class: "value" }, value),
    sub ? el("div", { class: "sub" }, sub) : null,
  );
}

function drawServerPage(name) {
  const main = document.getElementById("main");
  const server = state?.servers?.find((s) => s.name === name);
  if (!state) {
    main.replaceChildren(el("div", { class: "empty" }, "Loading…"));
    return;
  }
  if (!server) {
    main.replaceChildren(
      el(
        "div",
        { class: "empty" },
        `No Docker server named ${name}. `,
        el("a", { href: "#/" }, "Back"),
      ),
    );
    return;
  }
  // Built once per visit; later updates only redraw the parts that change, so the log and
  // the command box keep their place.
  if (!main.querySelector(`[data-server="${CSS.escape(name)}"]`)) {
    main.replaceChildren(
      el(
        "div",
        { "data-server": name },
        el("a", { href: "#/", class: "back" }, "← All servers"),
        el("div", { id: "head", class: "page-head" }),
        el("div", { id: "tiles", class: "tiles" }),
        el(
          "section",
          { class: "section" },
          el("h2", {}, "From the internet"),
          el("div", { id: "outside", class: "outside" }),
        ),
        el(
          "section",
          { class: "section" },
          el("h2", {}, "Last hour"),
          el("div", { id: "charts", class: "charts" }, "Collecting…"),
        ),
        el(
          "section",
          { class: "section" },
          el("h2", {}, "Backups"),
          el("div", { id: "backups" }),
        ),
        el(
          "section",
          { class: "section" },
          el("h2", {}, "Log and console"),
          el("div", { id: "log", class: "log", "aria-live": "off" }),
          el(
            "form",
            {
              class: "console",
              id: "console",
              onsubmit: (e) => sendCommand(e, name),
            },
            el("input", {
              name: "command",
              placeholder:
                "Server command, like: say hello  ·  whitelist add Alex  ·  time set day",
              autocomplete: "off",
            }),
            el("button", { class: "button primary", type: "submit" }, "Send"),
          ),
        ),
      ),
    );
    openLog(name);
    loadHistory(name);
  }
  const up = isUp(server);
  update(
    document.getElementById("head"),
    el("h1", {}, server.name),
    pill(server),
    actionButtons(server),
  );
  const memSub = server.ram_allocation_bytes
    ? `heap ${server.ram_allocation}`
    : null;
  update(
    document.getElementById("tiles"),
    tile(
      "Players",
      playersText(server),
      server.player_names?.length
        ? server.player_names.join(", ")
        : up
          ? "nobody on"
          : null,
    ),
    tile(
      "CPU",
      up ? percent(server.cpu) : "–",
      `of the PC (${state.pc.cores || "?"} threads)`,
    ),
    tile("RAM", up ? bytes(server.mem) : "–", memSub),
    tile(
      "Uptime",
      up && server.started ? duration(Date.now() / 1000 - server.started) : "–",
      server.restarts
        ? `${server.restarts} crash restart(s)`
        : server.state === "crashed"
          ? `exit code ${server.exit_code}`
          : null,
    ),
    tile("Version", `${server.mc_version}`, server.loader),
    tile(
      "Address",
      `localhost:${server.game_port}`,
      server.bind_address === "0.0.0.0"
        ? `network: ${state.pc.lan || "this PC's address"}:${server.game_port}`
        : "this PC only",
    ),
    tile(
      "World",
      bytes(server.world_size),
      `whole folder ${bytes(server.data_size)}`,
    ),
    tile(
      "Backups",
      bytes(server.backups?.total_size),
      `last: ${lastBackup(server)}`,
    ),
  );
  drawOutside(server);
  drawBackups(server);
  drawCharts(server);
  // The log ends when the server stops; pick it up again once it is back.
  if (log && log.name === name && log.ended && up) openLog(name);
}

function drawOutside(server) {
  update(
    document.getElementById("outside"),
    el("div", {}, outsideLines(server)),
    server.public
      ? el(
          "button",
          {
            class: "button small",
            disabled: !isUp(server) || server.outside?.checking,
            title: isUp(server) ? "" : "Start the server first",
            onclick: withServer(server.name, checkOutside),
          },
          "Check from the internet",
        )
      : null,
    server.public
      ? el(
          "p",
          { class: "muted" },
          "Asks mcsrvstat.us (a public Minecraft status service) to connect from the internet, as a player would. Checked on its own every hour while it runs and this page is open.",
        )
      : null,
  );
}

function drawBackups(server) {
  const rows = ["auto", "manual", "shutdown", "prerestore"].map((kind) => {
    const b = server.backups?.[kind] || {};
    return el(
      "tr",
      {},
      el(
        "td",
        {},
        {
          auto: "Automatic (every 24h)",
          manual: "Manual (live)",
          shutdown: "Shutdown (full)",
          prerestore: "Before a restore (full)",
        }[kind],
      ),
      el("td", {}, b.count ?? 0),
      el(
        "td",
        {},
        b.newest_time
          ? `${new Date(b.newest_time).toLocaleString()} (${ago(b.newest_time)})`
          : "none",
      ),
      el("td", {}, bytes(b.newest_size)),
    );
  });
  update(
    document.getElementById("backups"),
    el(
      "table",
      {},
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          el("th", {}, "Kind"),
          el("th", {}, "Kept"),
          el("th", {}, "Newest"),
          el("th", {}, "Size"),
        ),
      ),
      el("tbody", {}, rows),
    ),
    el(
      "p",
      { class: "muted" },
      `In docker/servers/${server.name}/backups/ · the newest 10 of each kind are kept (5 from before a restore). Use “Restore…” above to put one back.`,
    ),
  );
}

function drawCharts(server) {
  const box = document.getElementById("charts");
  if (!historyData) return;
  const now = Date.now() / 1000;
  const points = historyData.points;
  box.replaceChildren(
    chart({
      title: "CPU (% of the PC)",
      points,
      index: 1,
      color: "var(--chart-cpu)",
      max: 10,
      format: (v) => `${v.toFixed(v < 10 ? 1 : 0)}%`,
      now,
    }),
    chart({
      title: "RAM",
      points,
      index: 2,
      color: "var(--chart-ram)",
      max: server.ram_allocation_bytes || 0,
      format: bytes,
      now,
    }),
    chart({
      title: "Players",
      points,
      index: 3,
      color: "var(--chart-players)",
      max: 2,
      format: (v) => `${Math.round(v)}`,
      now,
    }),
  );
}

async function loadHistory(name) {
  clearTimeout(historyTimer);
  if (route?.page !== "server" || route.name !== name) return;
  try {
    historyData = await api(`/api/history/${encodeURIComponent(name)}`);
    const server = state?.servers?.find((s) => s.name === name);
    if (server && document.getElementById("charts")) drawCharts(server);
  } catch {
    // Try again at the next tick.
  }
  historyTimer = setTimeout(() => loadHistory(name), HISTORY_MS);
}

function logLine(text, cls) {
  const box = document.getElementById("log");
  if (!box) return;
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  let kind = cls;
  if (!kind && /\b(WARN|WARNING)\b/.test(text)) kind = "warn";
  if (!kind && /\b(ERROR|FATAL|Exception)\b/.test(text)) kind = "error";
  box.append(el("div", { class: kind || null }, text));
  while (box.childElementCount > LOG_LINES) box.firstElementChild.remove();
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

function closeLog() {
  if (log?.source) log.source.close();
  log = null;
}

function openLog(name) {
  closeLog();
  const box = document.getElementById("log");
  if (box) box.replaceChildren();
  const source = new EventSource(`/api/log/${encodeURIComponent(name)}`);
  log = { name, source, ended: false };
  source.onmessage = (event) => logLine(JSON.parse(event.data));
  source.addEventListener("end", () => {
    source.close();
    if (log?.source === source) log.ended = true;
    logLine("(the log stopped: the server is not running)", "me");
  });
  source.onerror = () => {
    source.close();
    if (log?.source === source) log.ended = true;
  };
}

async function sendCommand(event, name) {
  event.preventDefault();
  const input = event.target.elements.command;
  const command = input.value.trim();
  if (!command) return;
  const server = state?.servers?.find((s) => s.name === name);
  if (command.replace(/^\//, "").toLowerCase() === "stop") {
    input.value = "";
    if (server) await stopServer(server);
    return;
  }
  input.value = "";
  logLine(`> ${command}`, "me");
  try {
    const result = await api(`/api/command/${encodeURIComponent(name)}`, {
      command,
    });
    for (const line of (result.output || "(no reply)").split("\n"))
      logLine(line, "me");
  } catch (error) {
    logLine(`! ${error.message}`, "error");
  }
}

// ------------------------------------------------------------------ new server

async function openNewDialog() {
  const dialog = document.getElementById("new-dialog");
  const form = document.getElementById("new-form");
  const select = form.elements.instance;
  select.replaceChildren(el("option", { value: "" }, "Loading…"));
  dialog.showModal();
  try {
    const instances = await api("/api/instances");
    select.replaceChildren(
      el(
        "option",
        { value: "" },
        instances.length
          ? "Pick one…"
          : "No Modrinth or CurseForge instances found",
      ),
      ...instances.map((i) =>
        el("option", { value: i.path }, `${i.name} (${i.launcher})`),
      ),
    );
  } catch (error) {
    select.replaceChildren(el("option", { value: "" }, error.message));
  }
}

async function submitNew(event) {
  event.preventDefault();
  const form = event.target;
  const body = {
    name: form.elements.name.value.trim(),
    instance: form.elements.instance.value,
    ram: form.elements.ram.value.trim(),
    no_mods: form.elements.no_mods.checked,
  };
  try {
    const job = await api("/api/new", body);
    document.getElementById("new-dialog").close();
    form.reset();
    addJob(job);
  } catch (error) {
    alert(error.message);
  }
}

// ------------------------------------------------------------------ routing and polling

function parseRoute() {
  const match = location.hash.match(/^#\/server\/(.+)$/);
  return match
    ? { page: "server", name: decodeURIComponent(match[1]) }
    : { page: "home" };
}

function draw() {
  drawPc();
  if (route.page === "server") drawServerPage(route.name);
  else drawHome();
}

async function refresh() {
  if (document.hidden) return; // A phone in a pocket: don't use its battery and data.
  const offline = document.getElementById("offline");
  try {
    state = await api("/api/state");
    offline.hidden = true;
    // Followed before the connection dropped: pick them up again.
    for (const [id, job] of jobs) if (!job.view.done) pollJob(id);
    // Actions started elsewhere (another tab, before a reload) still show up.
    for (const job of state.jobs) if (!job.done) addJob(job);
  } catch {
    // Keep the last state; the next poll tries again.
    offline.hidden = false;
  }
  draw();
}

function onRoute() {
  const next = parseRoute();
  if (route && route.page === next.page && route.name === next.name) return;
  route = next;
  closeLog();
  historyData = null;
  clearTimeout(historyTimer);
  document.getElementById("main").replaceChildren();
  draw();
}

window.addEventListener("hashchange", onRoute);
document.addEventListener("visibilitychange", refresh);
document.getElementById("new-button").addEventListener("click", openNewDialog);
document.getElementById("new-form").addEventListener("submit", submitNew);
document
  .getElementById("new-cancel")
  .addEventListener("click", () =>
    document.getElementById("new-dialog").close(),
  );
onRoute();
refresh();
setInterval(refresh, POLL_MS);
