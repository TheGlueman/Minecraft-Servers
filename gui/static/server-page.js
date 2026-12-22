// One server's page: its numbers, graphs, backups, log and console.

import { actionButtons, checkOutside, stopServer } from "./actions.js";
import {
  isUp,
  lastBackup,
  outsideLines,
  pill,
  playersText,
} from "./describe.js";
import { ago, bytes, duration, el, percent, svg, update } from "./helpers.js";
import { api, state, withServer } from "./state.js";

const HISTORY_MS = 10000;
const LOG_LINES = 2000;
const HOUR = 3600;
let shown = null; // the name of the server on the page now
let historyData = null;
let historyTimer = null;
let log = null; // { name, source, ended }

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

export function drawServerPage(name) {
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
    shown = name;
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
  if (shown !== name) return;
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

// leaveServerPage: stop following the server that was on the page.
export function leaveServerPage() {
  shown = null;
  closeLog();
  historyData = null;
  clearTimeout(historyTimer);
}
