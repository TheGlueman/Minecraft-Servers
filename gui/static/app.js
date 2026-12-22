// The server page for docker.sh: polls /api/state, draws the home page or one server's page,
// and runs actions through the API (which runs docker.sh). No libraries and no build step: the
// browser loads this file and the ones it imports.

import { drawHome, drawPc } from "./home.js";
import { followJobs } from "./jobs.js";
import { openNewDialog, submitNew } from "./new-server.js";
import { drawServerPage, leaveServerPage } from "./server-page.js";
import { onRefresh, refresh } from "./state.js";

const POLL_MS = 3000;
let route = null;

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

function onRoute() {
  const next = parseRoute();
  if (route && route.page === next.page && route.name === next.name) return;
  route = next;
  leaveServerPage();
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
onRefresh((connected) => {
  if (connected) followJobs();
  draw();
});
onRoute();
refresh();
setInterval(refresh, POLL_MS);
