// The "New server" dialog.

import { el } from "./helpers.js";
import { addJob } from "./jobs.js";
import { api } from "./state.js";

export async function openNewDialog() {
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

export async function submitNew(event) {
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
