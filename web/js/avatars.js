import { ROLES } from "./state.js";

const INK = "#1e2430";
const SKIN = "#f2c9a0";
const SKIN_SHADOW = "#d9a97b";
const CREAM = "#fff8e7";

const PALETTE = Object.freeze({
  lead: { main: "#2e5bff", dark: "#1b3aa8", light: "#9db4ff", soft: "#e4eaff" },
  dev: { main: "#2f7d4f", dark: "#1d5233", light: "#a8d8b9", soft: "#e3f3e8" },
  qa: { main: "#d98b16", dark: "#8f5a08", light: "#f6cf8b", soft: "#fbefd4" },
  release: { main: "#7b4fd1", dark: "#4e2f8c", light: "#c9b4f0", soft: "#eee8fb" },
});

function rect(parts, x, y, width, height, fill) {
  parts.push(
    `<rect x="${x}" y="${y}" width="${width}" height="${height}" fill="${fill}"/>`,
  );
}

function baseHead(parts) {
  // Outline
  rect(parts, 5, 1, 6, 1, INK);
  rect(parts, 4, 2, 8, 1, INK);
  rect(parts, 3, 3, 10, 1, INK);
  rect(parts, 3, 4, 1, 4, INK);
  rect(parts, 12, 4, 1, 4, INK);
  rect(parts, 3, 8, 10, 1, INK);
  rect(parts, 4, 9, 8, 1, INK);
  rect(parts, 5, 10, 6, 1, INK);
  // Skin
  rect(parts, 5, 2, 6, 1, SKIN);
  rect(parts, 4, 3, 8, 1, SKIN);
  rect(parts, 4, 4, 8, 4, SKIN);
  rect(parts, 4, 8, 8, 1, SKIN_SHADOW);
  rect(parts, 5, 9, 6, 1, SKIN);
  // Eyes
  rect(parts, 5, 5, 2, 1, INK);
  rect(parts, 9, 5, 2, 1, INK);
  // Mouth
  rect(parts, 7, 7, 2, 1, "#a34a3a");
}

function baseBody(parts, palette) {
  // Shoulders and torso
  rect(parts, 2, 11, 12, 1, INK);
  rect(parts, 1, 12, 14, 1, INK);
  rect(parts, 1, 13, 14, 2, INK);
  rect(parts, 3, 11, 10, 1, palette.main);
  rect(parts, 2, 12, 12, 3, palette.main);
  // Shirt panel
  rect(parts, 5, 11, 6, 4, CREAM);
  rect(parts, 6, 12, 4, 3, CREAM);
  // Arms
  rect(parts, 1, 12, 1, 2, palette.dark);
  rect(parts, 14, 12, 1, 2, palette.dark);
  // Collar
  rect(parts, 7, 11, 2, 1, palette.light);
}

const ACCESSORIES = {
  lead(parts, palette) {
    // Work cap
    rect(parts, 5, 0, 6, 1, INK);
    rect(parts, 4, 1, 8, 1, INK);
    rect(parts, 3, 2, 10, 1, palette.dark);
    rect(parts, 4, 0, 6, 1, palette.main);
    rect(parts, 5, 1, 6, 1, palette.main);
    rect(parts, 4, 2, 8, 1, palette.main);
    rect(parts, 3, 3, 10, 1, palette.dark);
    // Tie
    rect(parts, 7, 11, 2, 1, palette.dark);
    rect(parts, 7, 12, 2, 3, palette.dark);
    rect(parts, 8, 12, 1, 2, palette.light);
  },
  dev(parts, palette) {
    // Headphone band
    rect(parts, 4, 0, 8, 1, INK);
    rect(parts, 3, 1, 2, 2, palette.dark);
    rect(parts, 11, 1, 2, 2, palette.dark);
    rect(parts, 4, 0, 8, 1, palette.main);
    rect(parts, 3, 1, 1, 2, palette.main);
    rect(parts, 12, 1, 1, 2, palette.main);
    // Ear cups
    rect(parts, 2, 4, 2, 3, INK);
    rect(parts, 12, 4, 2, 3, INK);
    rect(parts, 2, 4, 1, 3, palette.dark);
    rect(parts, 13, 4, 1, 3, palette.dark);
    // Hoodie strings
    rect(parts, 6, 12, 1, 2, CREAM);
    rect(parts, 9, 12, 1, 2, CREAM);
    rect(parts, 6, 14, 1, 1, palette.dark);
    rect(parts, 9, 14, 1, 1, palette.dark);
  },
  qa(parts, palette) {
    // Glasses
    rect(parts, 4, 4, 3, 2, INK);
    rect(parts, 9, 4, 3, 2, INK);
    rect(parts, 7, 5, 2, 1, INK);
    rect(parts, 5, 5, 1, 1, palette.light);
    rect(parts, 10, 5, 1, 1, palette.light);
    // Clipboard badge
    rect(parts, 10, 12, 4, 3, INK);
    rect(parts, 11, 12, 2, 3, palette.main);
    rect(parts, 11, 13, 1, 1, CREAM);
    rect(parts, 12, 14, 1, 1, CREAM);
    rect(parts, 13, 13, 1, 1, CREAM);
  },
  release(parts, palette) {
    // Hard hat
    rect(parts, 5, 0, 6, 1, INK);
    rect(parts, 4, 1, 8, 1, INK);
    rect(parts, 3, 2, 10, 1, INK);
    rect(parts, 4, 0, 6, 1, palette.main);
    rect(parts, 4, 1, 8, 1, palette.main);
    rect(parts, 3, 2, 10, 1, palette.dark);
    rect(parts, 7, 0, 2, 2, palette.light);
    // Package
    rect(parts, 9, 12, 5, 3, INK);
    rect(parts, 10, 12, 3, 2, palette.main);
    rect(parts, 11, 12, 1, 3, palette.light);
  },
};

export function avatarSvg(role, size = 36) {
  const avatar = ROLES[role]?.avatar || role;
  const palette = PALETTE[avatar] || PALETTE.lead;
  const parts = [];
  rect(parts, 0, 0, 16, 16, palette.soft);
  baseBody(parts, palette);
  baseHead(parts);
  ACCESSORIES[avatar]?.(parts, palette);
  const label = ROLES[role]?.name || "Role";
  return `<svg viewBox="0 0 16 16" width="${size}" height="${size}" shape-rendering="crispEdges" role="img" aria-label="${label} pixel avatar" focusable="false">${parts.join("")}</svg>`;
}

export function avatarClass(role) {
  return `avatar avatar--${role}`;
}
