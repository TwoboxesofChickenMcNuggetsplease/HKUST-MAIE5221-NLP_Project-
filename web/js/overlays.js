const active = new Set();

function backdrop() {
  return document.getElementById("backdrop");
}

function sync() {
  const node = backdrop();
  if (!node) {
    return;
  }
  node.hidden = active.size === 0;
  document.body.classList.toggle("has-overlay", active.size > 0);
}

export function activateOverlay(name) {
  active.add(name);
  sync();
}

export function deactivateOverlay(name) {
  active.delete(name);
  sync();
}

export function isOverlayActive(name) {
  return active.has(name);
}

export function activeOverlays() {
  return [...active];
}

export function clearOverlays() {
  active.clear();
  sync();
}
