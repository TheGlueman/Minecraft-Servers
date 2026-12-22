// The "Restore…" dialog.

import { isUp } from "./describe.js";
import { ago, bytes, el, update } from "./helpers.js";
import { addJob } from "./jobs.js";
import { api, refresh } from "./state.js";

const KIND_TEXT = {
  auto: "Automatic",
  manual: "Manual",
  shutdown: "Shutdown",
  prerestore: "Before a restore",
};

// restoreServer: pick a backup, then how; runs docker.sh NAME restore BACKUP [...].
export function restoreServer(server) {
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
