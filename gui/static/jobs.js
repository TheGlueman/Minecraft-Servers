// The running actions: starts them, follows their output, and draws them at the side (at the
// bottom on a phone).

import { ask } from "./dialogs.js";
import { el, update } from "./helpers.js";
import { api, refresh, state } from "./state.js";

const JOB_POLL_MS = 1000;
const PHONE = window.matchMedia("(max-width: 640px)");
const jobs = new Map(); // id -> { view, lines, collapsed, polling }

export async function runAction(name, action) {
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

export function addJob(view) {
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

export function followJobs() {
  // Followed before the connection dropped: pick them up again.
  for (const [id, job] of jobs) if (!job.view.done) pollJob(id);
  // Actions started elsewhere (another tab, before a reload) still show up.
  for (const job of state.jobs) if (!job.done) addJob(job);
}
