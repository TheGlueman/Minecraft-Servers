// The home page: a card per server, and the strip with this PC's own numbers.

import { actionButtons } from "./actions.js";
import {
  address,
  isUp,
  lastBackup,
  outsideLines,
  pill,
  playersText,
} from "./describe.js";
import { bar, bytes, duration, el, percent, update } from "./helpers.js";
import { state } from "./state.js";

export function drawPc() {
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

export function drawHome() {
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
