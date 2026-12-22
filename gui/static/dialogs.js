// The questions the page asks before it does something.

import { el } from "./helpers.js";

export function ask(title, text, okLabel = "OK", danger = false) {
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
export function choose(title, text, choices) {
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
