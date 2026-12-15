// Draws Spacedive's arrow into every <i class="arrow" data-size="22" data-state="working"> and fills .stars.
// The arrow is the app icon's pointer: tip at (3, 3) of a 28 box, wings 20.5 degrees either side of a 57 degree
// axis, 21 long, the notch 0.74 of the way down. A lit half and a shaded half give it a crisp fold.
const ARROW = { tip: [3, 3], a: [19.881, 15.491], notch: [11.464, 16.033], b: [7.545, 23.502] };
const ARROW_COLORS = {
  idle: ["#5C8DFF", "#2F6BFF", "#6B5CFF"],
  working: ["#5C8DFF", "#2F6BFF", "#6B5CFF"],
  muted: ["#8996BA", "#7C8AB0", "#5E6A8F"],
  error: ["#DD5E62", "#D8484D", "#C94448"],
  white: ["#FFFFFF", "#F2F4FF", "#C9D2FF"],
};
let arrowId = 0;

function arrowSVG(size, state = "idle", glow = true) {
  const [c0, c1, c2] = ARROW_COLORS[state] || ARROW_COLORS.idle;
  const id = "ar" + arrowId++;
  const p = (pts) => pts.map((q) => q.join(",")).join(" ");
  const shadow = !glow ? "" : state === "white"
    ? "drop-shadow(0 6px 14px rgba(5,8,30,.55))"
    : "drop-shadow(0 0 " + (size * 0.28).toFixed(1) + "px rgba(107,92,255,.55)) drop-shadow(0 2px 3px rgba(13,21,52,.28))";
  return `<svg width="${size}" height="${size}" viewBox="0 0 28 28" style="filter:${shadow}">
    <defs>
      <linearGradient id="${id}a" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${c0}"/><stop offset="1" stop-color="${c1}"/></linearGradient>
      <linearGradient id="${id}b" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${c1}"/><stop offset="1" stop-color="${c2}"/></linearGradient>
    </defs>
    <polygon points="${p([ARROW.tip, ARROW.a, ARROW.notch])}" fill="url(#${id}a)"/>
    <polygon points="${p([ARROW.tip, ARROW.b, ARROW.notch])}" fill="url(#${id}b)"/>
    <polygon points="${p([ARROW.tip, ARROW.a, ARROW.notch, ARROW.b])}" fill="none" stroke="rgba(20,22,28,${state === "white" ? 0.12 : 0.28})" stroke-width="0.6" stroke-linejoin="miter"/>
  </svg>`;
}

// The comet tail: one tapered ribbon along a quadratic curve, widest at the arrow, blue into violet and out.
function cometPath(p0, c, p1, from, to, width) {
  const pt = (t) => [(1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * c[0] + t * t * p1[0], (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * c[1] + t * t * p1[1]];
  const n = 40, left = [], right = [];
  for (let i = 0; i <= n; i++) {
    const t = from + (to - from) * (i / n);
    const a = pt(Math.max(0, t - 0.002)), b = pt(Math.min(1, t + 0.002));
    let dx = b[0] - a[0], dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1; dx /= len; dy /= len;
    const w = width * Math.pow(i / n, 1.4) / 2;
    const q = pt(t);
    left.push([q[0] - dy * w, q[1] + dx * w]);
    right.push([q[0] + dy * w, q[1] - dx * w]);
  }
  const all = left.concat(right.reverse());
  return { d: "M" + all.map((q) => q[0].toFixed(1) + " " + q[1].toFixed(1)).join(" L") + " Z", head: pt(to), tail: pt(from) };
}

function drawArrows(root = document) {
  root.querySelectorAll("i.arrow").forEach((el) => {
    el.innerHTML = arrowSVG(+(el.dataset.size || 22), el.dataset.state || "idle", el.dataset.glow !== "0");
  });
}

function drawStars(root = document) {
  root.querySelectorAll(".stars").forEach((box) => {
    let seed = +(box.dataset.seed || 7);
    const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const n = +(box.dataset.n || 70), h = +(box.dataset.h || 1);
    let html = "";
    for (let i = 0; i < n; i++) {
      const s = rnd() < 0.85 ? 1.4 : 2.2;
      html += `<i style="left:${(rnd() * 100).toFixed(2)}%;top:${(rnd() * 100 * h).toFixed(2)}%;width:${s}px;height:${s}px;opacity:${(0.18 + rnd() * 0.5).toFixed(2)}"></i>`;
    }
    box.innerHTML = html;
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const q = location.search;
  if (q.includes("light")) document.body.classList.add("light");
  if (q.includes("dark")) document.body.classList.add("dark");
  drawArrows(); drawStars();
});
