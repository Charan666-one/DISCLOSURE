// Artwork for the sign-in hero, all drawn in SVG: three blueprint sheets of one
// project (a weather station), the layer hidden under each, and the things lying
// on them. sheet(n) and sheet(n, true) share one drawing, so the lens lines up exactly.
const text = (x, y, value, cls = "", extra = "") => `<text x="${x}" y="${y}" class="${cls}" ${extra}>${value}</text>`;
const line = (d, cls = "ln") => `<path d="${d}" class="${cls}"/>`;
const rect = (x, y, w, h, cls = "ln", r = 0) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" class="${cls}"/>`;
const circle = (x, y, r, cls = "ln") => `<circle cx="${x}" cy="${y}" r="${r}" class="${cls}"/>`;
const head = (x, y, angle, cls = "hot-fill") => `<path d="M0 0l-11-5v10z" transform="translate(${x} ${y}) rotate(${angle})" class="${cls}"/>`;

function paper(number, name) {
  let minor = "", major = "";
  for (let x = 20; x < 900; x += 20) (x % 100 ? (minor += `M${x} 0V605`) : (major += `M${x} 0V605`));
  for (let y = 20; y < 605; y += 20) (y % 100 ? (minor += `M0 ${y}H900`) : (major += `M0 ${y}H900`));
  return `${rect(0, 0, 900, 605, "sheet")}${line(minor, "grid")}${line(major, "grid strong")}
<path d="M298 0h4v605h-4zM598 0h4v605h-4zM0 300h900v4H0z" class="fold"/>
${rect(18, 18, 864, 569, "ln thin")}${rect(24, 24, 852, 557)}
${rect(626, 515, 250, 66, "ln panel")}${line("M626 548H876M766 548V581", "ln thin")}
${text(638, 539, "Weather station", "big")}${text(638, 570, name)}${text(776, 570, `Sheet ${number} of 3`, "mono")}`;
}

// ---------------------------------------------------------------- sheet 1: the thing, and the work inside it
const PARTS = [["Wind cups", "3 h"], ["Wind vane", "2 h"], ["Sensor shield", "1 h"], ["Rain gauge", "2 h"], ["Logger box", "4 h"], ["Mast and tripod", "done"]];
const BALLOONS = [[140, 168, "M152 158L180 112"], [560, 160, "M549 151L486 104"], [520, 245, "M506 245H424"], [130, 262, "M144 264L212 272"], [500, 352, "M486 354L362 364"], [500, 450, "M487 455L398 484"]];

function planBase() {
  const cup = (x, y, dir) => line(`M${x} ${y - 13}a13 13 0 0 ${dir} 0 26z`, "ln fill");
  const shield = Array.from({ length: 6 }, (_, i) => `<ellipse cx="392" cy="${206 + i * 12}" rx="${i ? 31 : 27}" ry="7" class="ln fill"/>`).join("");
  let hatch = "";
  for (let x = 100; x < 560; x += 14) hatch += `M${x} 505l-9 11`;
  const rows = PARTS.map(([name], i) => `${line(`M626 ${318 + i * 27}H876`, "ln thin")}${text(640, 337 + i * 27, i + 1, "mono")}${text(672, 337 + i * 27, name)}`).join("");
  return `${line("M90 505H560")}${line(hatch, "ln thin")}
${rect(326, 130, 8, 270, "ln fill")}${line("M330 400L250 505M330 400L410 505M330 400V505M283 462H377")}${rect(318, 392, 24, 14, "ln fill")}
${line("M214 126H446V134H214z", "ln fill")}${line("M215 126V104M445 126V104")}
${line("M175 98H255M215 98l0 0")}${cup(177, 98, 0)}${cup(253, 98, 1)}${circle(215, 98, 11, "ln fill")}${circle(215, 98, 4)}
${line("M398 98H486")}${line("M398 98l-26-15h16l22 15-22 15h-16z", "ln fill")}${line("M486 91l18 7-18 7z", "ln fill")}${circle(445, 98, 6, "ln fill")}
${line("M334 235H362")}${shield}
${line("M326 296H262")}${line("M208 252H272L260 280V326H220V280z", "ln fill")}${line("M220 280H260", "ln thin")}
${rect(296, 332, 68, 58, "ln fill", 3)}${rect(302, 338, 56, 46, "ln thin", 2)}${line("M306 332V312M302 312H310")}${circle(352, 361, 2.5)}
${line("M80 130H100M80 505H100M90 130V505", "ln thin")}${head(90, 130, -90, "line-fill")}${head(90, 505, 90, "line-fill")}
${text(0, 0, "3.00 m", "mono", 'transform="translate(82 345) rotate(-90)"')}
${circle(735, 200, 62)}${circle(735, 200, 8)}${line("M735 192V138M728 204L681 231M742 204L789 231")}${line("M660 200H810M735 125V275", "ln centre")}${text(690, 292, "Tripod from above", "small")}
${BALLOONS.map(([x, y, d], i) => `${line(d, "ln thin")}${circle(x, y, 14, "ln fill")}${text(x, y + 5, i + 1, "mono mid")}`).join("")}
${rows}${line("M626 480H876M660 318V480", "ln thin")}`;
}

function planHidden() {
  const arrow = (d, x, y, a) => line(d, "hot dash") + head(x, y, a);
  return `${line("M308 346h16v12h-16zM332 346h18v20h-18zM308 366h16v10h-16zM324 352h8M324 371h12v-5M341 346v-6", "hot")}
${line("M392 206V266M384 222h16v16h-16zM388 246h8", "hot")}
${line("M214 258L240 280L266 258M240 280V318", "hot")}
${circle(500, 352, 21, "hot")}${text(528, 350, "Start here", "note")}${text(528, 367, "4 h, nothing in the way", "note small")}
${arrow("M480 344C410 300 450 270 436 250", 433, 244, -110)}${arrow("M500 330C480 250 610 220 580 172", 577, 167, -120)}${arrow("M482 340C400 280 300 220 160 176", 156, 173, 198)}
${text(162, 188, "3 h, after 5", "note")}${text(582, 158, "2 h, after 5", "note")}${text(542, 243, "1 h, after 5", "note")}
${circle(130, 262, 21, "hot")}${text(106, 304, "Blocked:", "note")}${text(106, 321, "seal not here yet", "note small")}
${line("M524 448l8 8 15-18", "hot thick")}${text(554, 455, "Up since Sunday", "note small")}
${PARTS.map(([, hours], i) => text(864, 337 + i * 27, hours, "note end")).join("")}
${text(640, 502, "12 hours left in 5 parts", "note")}`;
}

// ---------------------------------------------------------------- sheet 2: one line in, sorted, then your decision
const TRAYS = [["Task", "Order spare cups"], ["Idea", "Add a solar panel"], ["Completed", "Mast is up"], ["Blocker", "Gauge leaks"], ["Note", "Shop shuts at 5"]];
const trayX = (i) => 112 + i * 160;

function captureBase() {
  const trays = TRAYS.map(([name], i) => {
    const x = trayX(i);
    return `${line(`M${x} 232V312`)}${head(x, 316, 90, "line-fill")}${rect(x - 38, 322, 60, 60, "ln fill")}${rect(x - 26, 334, 60, 50, "ln fill")}
${line(`M${x - 60} 352l10 58h100l10-58z`, "ln fill")}${line(`M${x - 57} 366h114`, "ln thin")}${text(x, 394, name, "mid")}${line(`M${x} 410V444`, "ln thin")}`;
  }).join("");
  return `${text(170, 84, "One line, typed", "small")}${rect(170, 92, 480, 52, "ln fill", 6)}${text(190, 124, "Rain gauge leaks at the seam", "mono typed")}${line("M476 106V131", "ln thick")}
${line("M410 144V180")}${line("M410 180l24 20-24 20-24-20z", "ln fill")}${text(444, 197, "Sorted on the spot", "small")}
${line("M410 220V232M112 232H752")}${trays}
${line("M112 444H752M432 444V478", "ln centre")}
${rect(112, 478, 400, 88, "ln fill", 4)}${text(130, 504, "Your project")}
${line("M330 492h52v16h-52zM280 532h52v16h-52zM354 532h52v16h-52zM428 532h52v16h-52zM356 508V520M306 532V520H454V532M380 520V532")}
${text(130, 550, "changes when you say so", "small")}`;
}

function captureHidden() {
  return `${line("M410 144V180l24 20-24 20V232H592V312", "hot thick")}${head(592, 318, 90)}
${line("M190 132H468", "hot dash")}${text(496, 124, "kept word for word", "note")}
${TRAYS.map(([, example], i) => text(trayX(i), 346, example, `note mid${example.length > 13 ? " small" : ""}`)).join("")}
${line("M592 410V444H432V476", "hot thick")}${head(432, 480, 90)}${rect(424, 526, 60, 28, "hot", 4)}
${rect(530, 452, 290, 52, "hot chip", 6)}${text(544, 474, "Mark “Rain gauge” as blocked?", "note")}${text(544, 494, "Yes, or leave it in the Inbox", "note small")}`;
}

// ---------------------------------------------------------------- sheet 3: the schedule, and what it does not say
const WEEK = 106, LEFT = 200;
const BARS = [["Mast and tripod", 0, 0.8, 1], ["Logger box", 0.8, 2.1, 1], ["Wind cups", 2.1, 3.2, 0.4], ["Wind vane", 2.6, 3.7, 0], ["Sensor shield", 3.7, 4.4, 0], ["Rain gauge", 4.4, 5.4, 0]];
const weekX = (week) => LEFT + week * WEEK;
const rowY = (i) => 118 + i * 60;

function finishBase() {
  const weeks = Array.from({ length: 7 }, (_, i) => line(`M${weekX(i)} 66V478`, "ln thin") + (i < 6 ? text(weekX(i) + 5, 86, `Week ${i + 1}`, "mono") : "")).join("");
  const rows = BARS.map(([name, from, to, done], i) => {
    const x = weekX(from), w = (to - from) * WEEK;
    return `${line(`M44 ${rowY(i) + 42}H${weekX(6)}`, "ln thin")}${text(52, rowY(i) + 18, name)}${rect(x, rowY(i), w, 26, "ln fill", 3)}${done ? rect(x + 4, rowY(i) + 4, (w - 8) * done, 18, "solid", 2) : ""}`;
  }).join("");
  return `${line(`M44 66H${weekX(6)}M44 100H${weekX(6)}M44 66V478`)}${weeks}${rows}
${line(`M${weekX(2.55)} 58V478`, "ln thick")}${text(weekX(2.55), 52, "Today", "mid")}
${line(`M${weekX(6)} ${rowY(5) + 1}l12 12-12 12-12-12z`, "ln fill")}${text(weekX(6) + 14, rowY(5) - 5, "Switch on", "end small")}`;
}

function finishHidden() {
  const spot = (week, i, value, cls = "note") => text(weekX(week), rowY(i) + 18, value, cls);
  return `${spot(0.88, 0, "6 h, as planned")}${spot(2.2, 1, "7 h, planned 4")}
${rect(weekX(2.1) - 6, rowY(2) - 6, 1.1 * WEEK + 12, 38, "hot thick", 6)}${spot(3.36, 2, "Do this next: fit the bearing")}
${line(`M${weekX(3.2)} ${rowY(2) + 32}V${rowY(4) + 13}H${weekX(3.7) - 6}`, "hot dash")}${head(weekX(3.7) - 1, rowY(4) + 13, 0)}
${line(`M${weekX(4.4)} ${rowY(4) + 26}V${rowY(5) - 6}`, "hot dash")}${head(weekX(4.4), rowY(5) - 1, 90)}
${spot(3.8, 3, "2 days to spare", "note small")}${spot(4.5, 4, "if this slips, so does the gauge", "note small")}
${line(`M${weekX(4.4) + 8} ${rowY(5) + 6}l14 14m0-14l-14 14`, "hot thick")}${text(weekX(4.4) + 30, rowY(5) + 18, "Blocked", "note")}
${text(52, 504, "Two weeks away? Read this row by row and carry on.", "note")}`;
}

const DRAWINGS = [["The parts", planBase, planHidden], ["From one line", captureBase, captureHidden], ["Six weeks", finishBase, finishHidden]];

/** One sheet; with `hidden` the same drawing plus the layer only the lens shows. */
export function sheet(index, hidden = false) {
  const [name, base, layer] = DRAWINGS[index];
  return `<svg viewBox="0 0 900 605" aria-hidden="true" focusable="false">${paper(index + 1, name)}${base()}${hidden ? `<g class="hidden-layer">${layer()}</g>` : ""}</svg>`;
}

// ---------------------------------------------------------------- things lying on the sheets
const cutout = (w, h, body) => ({ w, h, art: `<svg viewBox="0 0 ${w} ${h}" aria-hidden="true" focusable="false">${body}</svg>` });
const lines = (rows, x, y, step, cls) => rows.map((row, i) => text(x, y + i * step, row, cls)).join("");
const sticky = (rows) => cutout(122, 116, `<path d="M2 2H120V92L98 114H2z" class="spark"/><path d="M120 92L98 114Q104 100 98 92z" class="spark-dark"/>${lines(rows, 14, 32, 23, "ink hand")}`);
const slip = (value, w) => cutout(w, 46, `<path d="M2 3H${w - 2}V40l-6 3-7-3-7 3-7-3-7 3-7-3H2z" class="paper"/><path d="M10 34H${w - 14}" class="rule"/>${text(12, 27, value, "ink hand")}`);

const photo = cutout(132, 118, `<path d="M1 1H131V117H1z" class="paper"/><path d="M9 9H123V90H9z" class="sky"/><path d="M9 72Q38 48 66 66T123 58V90H9z" class="hill"/><circle cx="98" cy="28" r="9" class="spark"/><path d="M52 66V36M44 36H60" class="ink-line"/>${text(10, 108, "The hill, facing west", "ink small")}`);
const bolts = cutout(78, 44, `<path d="M4 14l9-10h12l9 10-9 10H13z" class="metal"/><circle cx="19" cy="14" r="5" class="metal-dark"/><path d="M40 26l7-8 9 3 1 11-9 5-8-4z" class="metal"/><path d="M56 28l16 9-3 5-16-9z" class="metal-dark"/>`);
const cups = cutout(170, 150, `<path d="M85 74L34 44M85 74L138 50M85 74L84 122" class="rod"/>${[[30, 42, -30], [142, 48, 200], [84, 126, 80]].map(([x, y, a]) => `<g transform="translate(${x} ${y}) rotate(${a})"><path d="M-4-22A22 22 0 0 0-4 22z" class="spark"/><ellipse cx="-4" cy="0" rx="8" ry="22" class="spark-dark"/></g>`).join("")}<circle cx="85" cy="74" r="13" class="metal"/><circle cx="85" cy="74" r="5" class="metal-dark"/>`);
const pencil = cutout(250, 26, `<path d="M2 5H22V21H2z" class="eraser"/><path d="M22 4H34V22H22z" class="metal"/><path d="M34 4H212V10H34z" class="spark-light"/><path d="M34 10H212V17H34z" class="spark"/><path d="M34 17H212V22H34z" class="spark-dark"/><path d="M212 4L240 11V15L212 22Q218 13 212 4z" class="wood"/><path d="M236 10L248 13L236 16z" class="lead"/>`);
const eraser = cutout(76, 40, `<path d="M4 8Q4 3 9 3H66Q72 3 72 9V30Q72 36 66 36H9Q4 36 4 31z" class="paper"/><path d="M26 3H72V36H26z" class="lead"/>${text(36, 25, "SOFT", "small on-dark")}`);
const calendar = cutout(96, 104, `<path d="M2 6H94V102H2z" class="paper"/><path d="M2 6H94V32H2z" class="lead"/><path d="M22 0V14M74 0V14" class="rod"/>${text(48, 25, "March", "mid on-dark")}${text(48, 82, "14", "ink day mid")}`);
const seal = cutout(92, 92, `<circle cx="46" cy="46" r="43" class="spark"/><circle cx="46" cy="46" r="35" class="ink-line"/><path d="M29 47l12 12 23-26" class="ink-line heavy"/>`);
const windsock = cutout(200, 120, `<path d="M18 4V118" class="rod"/><path d="M20 14L62 22V74L20 84z" class="spark"/><path d="M62 22L104 32V70L62 74z" class="paper"/><path d="M104 32L144 44V70L104 70z" class="spark"/><path d="M144 44L182 58V74L144 70z" class="paper"/><ellipse cx="20" cy="49" rx="8" ry="35" class="spark-dark"/>`);
const clip = cutout(84, 62, `<path d="M26 30V14a16 16 0 0 1 32 0V30" class="rod"/><path d="M8 28H76L82 58H2z" class="metal-dark"/><path d="M8 28H76L77 34H7z" class="metal"/>`);
let ticks = "";
for (let i = 0; i <= 36; i += 1) ticks += `M${12 + i * 10} 2v${i % 5 ? 8 : 15}`;
const ruler = cutout(384, 40, `<path d="M1 1H383V39H1z" class="paper"/><path d="${ticks}" class="ink-line"/>${[0, 1, 2, 3, 4, 5, 6, 7].map((i) => text(12 + i * 50, 31, i * 5, "ink small mid")).join("")}`);

/** x, y: the surface point the item lies over; z: how high it floats. `label` marks items worth reading out. */
export const PERSISTENT = [
  { ...ruler, x: 300, y: 602, r: 1.5, z: 7 },
  { ...clip, x: 320, y: 8, r: 0, z: 22 },
];
export const ITEMS = [
  [
    { ...photo, x: 58, y: 548, r: -7, z: 14, label: "Photo of the hill where the station will stand" },
    { ...bolts, x: 440, y: 548, r: 12, z: 11 },
    { ...sticky(["Up before", "the spring", "storms"]), x: 846, y: 82, r: 5, z: 13, label: "Sticky note: up before the spring storms" },
    { ...cups, x: 52, y: 62, r: -8, z: 26 },
  ],
  [
    { ...slip("Add a solar panel?", 160), x: 84, y: 66, r: -7, z: 12, label: "Slip of paper: add a solar panel?" },
    { ...slip("Order spare cups", 150), x: 806, y: 66, r: 6, z: 15, label: "Slip of paper: order spare cups" },
    { ...eraser, x: 578, y: 548, r: -14, z: 16 },
    { ...pencil, x: 742, y: 176, r: -24, z: 26 },
  ],
  [
    { ...calendar, x: 862, y: 58, r: 7, z: 15, label: "Calendar page: 14 March" },
    { ...seal, x: 846, y: 176, r: -14, z: 11 },
    { ...sticky(["Bring", "the small", "spanner"]), x: 52, y: 552, r: -6, z: 13, label: "Sticky note: bring the small spanner" },
    { ...windsock, x: 528, y: 548, r: 4, z: 26 },
  ],
];

/** What each sheet says and hides, for people who read rather than look. */
export const CHAPTERS = [
  { name: "Plan", copy: "Break a project into parts you can finish, each with its hours and whatever has to come first.",
    hidden: "Under the lens: start with the logger box, 4 hours. The wind cups, vane and sensor shield wait for it. The rain gauge is blocked by a missing seal, and 12 hours of work are left.", rest: [540, 354] },
  { name: "Capture", copy: "Type one line and carry on. It is saved exactly as you wrote it, sorted, and matched to your project.",
    hidden: "Under the lens: “Rain gauge leaks at the seam” goes to Blocker, and DISCLOSURE asks before marking the rain gauge as blocked.", rest: [592, 350] },
  { name: "Finish", copy: "See what is late, what is blocked and what to do next, even after weeks away.",
    hidden: "Under the lens: do the wind cups next. The logger box took 7 hours instead of 4, the rain gauge is blocked, and it slips if the sensor shield does.", rest: [600, rowY(2) + 14] },
];

export const LENS = { w: 236, h: 420, ring: [118, 118], R: 94, mag: 1.65, zL: 44 };
export const lensShadow = `<svg viewBox="0 0 236 420" aria-hidden="true" focusable="false"><circle cx="118" cy="118" r="102"/><path d="M106 220h24l6 180h-36z"/></svg>`;
export const lensFrame = `<svg viewBox="0 0 236 420" aria-hidden="true" focusable="false"><path d="M108 216h20v34h-20z" class="metal"/><path d="M104 244h28l6 150q0 14-20 14t-20-14z" class="grip"/><path d="M112 252l-3 140" class="grip-light"/><path d="M103 244h30v10h-30z" class="spark"/><circle cx="118" cy="118" r="101" class="ring-dark"/><circle cx="118" cy="118" r="99" class="ring"/><path d="M46 86A79 79 0 0 1 96 41" class="glint"/></svg>`;
