// Building page elements, and writing numbers and times for people.

export function el(tag, attrs = {}, ...children) {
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
export function update(container, ...children) {
  const next = el("div", {}, ...children);
  if (next.innerHTML !== container.innerHTML)
    container.replaceChildren(...next.childNodes);
}

export function svg(tag, attrs = {}, ...children) {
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

export function bar(fraction) {
  const f = Math.max(0, Math.min(1, fraction || 0));
  const kind = f > 0.9 ? "bad" : f > 0.75 ? "warn" : "";
  return el(
    "div",
    { class: `bar ${kind}` },
    el("span", { style: `width:${(f * 100).toFixed(1)}%` }),
  );
}

export function bytes(value) {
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

export function percent(value) {
  return value === null || value === undefined
    ? "–"
    : `${value.toFixed(value < 10 ? 1 : 0)}%`;
}

export function duration(seconds) {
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

export function ago(iso) {
  if (!iso) return "never";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  return `${duration(seconds)} ago`;
}
