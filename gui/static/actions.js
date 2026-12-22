// A server's buttons, and what each one asks and does.

import { isUp } from "./describe.js";
import { ask, choose } from "./dialogs.js";
import { el } from "./helpers.js";
import { runAction } from "./jobs.js";
import { restoreServer } from "./restore.js";
import { api, busyJob, refresh, withServer } from "./state.js";

async function startServer(server) {
  await runAction(server.name, "start");
}

export async function stopServer(server) {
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

export async function checkOutside(server) {
  try {
    await api(`/api/outside/${encodeURIComponent(server.name)}`, {});
    await refresh();
  } catch (error) {
    alert(error.message);
  }
}

export function actionButtons(server, { compact = false } = {}) {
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
