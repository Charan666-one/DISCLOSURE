// The sign-in hero: a blueprint in CSS 3D that tilts to the pointer, with a lens
// that shows the work hidden under the drawing. mount() builds it, unmount()
// removes every node, listener, observer, timer and animation it created.
import { CHAPTERS, ITEMS, LENS, PERSISTENT, lensFrame, lensShadow, sheet } from "./hero-art.mjs";
import { H, W, applyPose, mountPose, placeItem, placeLens, spring, tilt, toStage, unproject } from "./hero-math.mjs";

const FRAME = { w: 1440, h: 900 };
const TILT = { x: 9, y: 11 };          // degrees across the whole section
const LENS_MARGIN = 8;
const LENS_RETURN_MS = 700;
const STEP_GAP_MS = 1100;
const SLIDE_MS = 800;
const SWIPE_PX = 50;
const FAILSAFE_MS = 6000;

let active = null;
let introSeen = false;

export function mount(root) {
  if (!active) active = create(root);
}
export function unmount() {
  active?.destroy();
  active = null;
}

function make(cls, html = "", parent = null) {
  const element = document.createElement("div");
  element.className = cls;
  element.innerHTML = html;
  parent?.append(element);
  return element;
}

function create(root) {
  const find = (selector) => root.querySelector(selector);
  const flight = find(".hero-flight");
  const copy = find("#hero-copy");
  const previous = find("[data-hero=previous]");
  const next = find("[data-hero=next]");
  const reducedQuery = matchMedia("(prefers-reduced-motion: reduce)");
  const events = new AbortController();
  const listen = (target, type, handler) => target.addEventListener(type, handler, { signal: events.signal });
  const animations = new Set();
  const timers = new Set();

  // ---------------------------------------------------------------- build
  const stage = make("hero-stage", "", flight);
  const obj = make("hero-obj", "", stage);
  make("hero-shadow", "", obj);
  for (const depth of [1, 2, 3]) make(`hero-edge edge-${depth}`, "", obj);
  const surface = make("hero-surface", "", obj);
  const leaf = make("hero-leaf hidden", "", obj);
  const sheets = CHAPTERS.map((_, index) => make("hero-sheet", sheet(index), surface));
  const groups = ITEMS.map((items) => buildItems(make("hero-chapter", "", obj), items));
  const persistent = buildItems(make("hero-persistent", "", obj), PERSISTENT);
  const lens = make("hero-lens", "", obj);
  lens.setAttribute("aria-hidden", "true");
  make("hero-lens-shadow", lensShadow, lens);
  const glass = make("hero-glass", "", lens);
  const inner = make("hero-inner", "", glass);
  const reveals = CHAPTERS.map((_, index) => make("hero-reveal", sheet(index, true), inner));
  make("hero-shine", "", lens);
  make("hero-lens-frame", lensFrame, lens);
  mountPose(stage, obj);

  function buildItems(group, items) {
    const pieces = items.map((item) => {
      const place = make("hero-item", "", group);
      const pop = make("hero-pop", "", place);
      const lift = make("hero-lift", "", pop);
      const art = make("hero-art", item.art, lift);
      if (item.label) { place.setAttribute("role", "img"); place.setAttribute("aria-label", item.label); } else place.setAttribute("aria-hidden", "true");
      // The tallest item stops just under the lens when it lifts.
      if (item.z > 22) place.classList.add("tall");
      placeItem(place, item);
      return { pop, art };
    });
    return { group, pieces };
  }

  // ---------------------------------------------------------------- state
  let index = 0;
  let busy = false;
  let pending = 0;
  let lastStep = -Infinity;
  let stacked = false;
  let visible = true;
  let ratio = 1;
  let lensReady = false;
  let pointer = null;      // last pointer position over the section
  let swipe = null;
  let returnTimer = 0;
  let target = [...CHAPTERS[0].rest];
  let springs = null;
  const lensAt = { u: target[0], v: target[1], r: 0 };

  const angleFor = (u) => -23 + ((u - W / 2) / (W / 2)) * 10;
  const drawLens = () => placeLens(lens, glass, inner, lensAt.u, lensAt.v, lensAt.r, LENS);

  function later(fn, delay) {
    const id = setTimeout(() => { timers.delete(id); fn(); }, delay);
    timers.add(id);
    return id;
  }
  function cancelTimer(id) { clearTimeout(id); timers.delete(id); }

  function show(to) {
    sheets.forEach((element, i) => { if (element.parentNode !== surface) surface.append(element); element.classList.toggle("hidden", i !== to); });
    leaf.classList.add("hidden");
  }
  function showReveal(to) { reveals.forEach((element, i) => element.classList.toggle("hidden", i !== to)); }
  function showItems(to) { groups.forEach(({ group }, i) => group.classList.toggle("hidden", i !== to)); }

  function writeCopy() {
    const chapter = CHAPTERS[index];
    find("#hero-sheet").textContent = `Sheet ${index + 1} of ${CHAPTERS.length}`;
    copy.querySelector("h2").textContent = chapter.name;
    copy.querySelector("[data-hero-text]").textContent = chapter.copy;
    copy.querySelector("[data-hero-hidden]").textContent = chapter.hidden;
    const focused = document.activeElement;
    previous.disabled = index === 0;
    next.disabled = index === CHAPTERS.length - 1;
    // A disabled button drops keyboard focus: hand it to the other one.
    if (focused === previous && previous.disabled) next.focus({ preventScroll: true });
    if (focused === next && next.disabled) previous.focus({ preventScroll: true });
  }

  // ---------------------------------------------------------------- animation helpers
  /** Runs one animation. The element's own style is always its finished state. */
  function play(element, frames, options) {
    const animation = element.animate(frames, { fill: "backwards", easing: "cubic-bezier(.2,.7,.2,1)", ...options });
    animations.add(animation);
    // One that holds its last frame stays listed until settle() cancels it, or it
    // would keep the items it lifted off invisible on the next visit.
    const holds = options.fill === "both";
    return animation.finished.catch(() => {}).finally(() => { if (!holds) animations.delete(animation); });
  }
  function stopAnimations() { for (const animation of [...animations]) animation.cancel(); animations.clear(); }

  function drop(pieces, delay = 0) {
    return Promise.all(pieces.flatMap(({ pop, art }, i) => {
      const timing = { duration: 640, delay: delay + i * 110 };
      return [
        play(pop, [{ transform: "translateZ(90px) translateY(-34px) scale(1.12)" }, { transform: "translateZ(0) translateY(0) scale(1)" }], { ...timing, easing: "cubic-bezier(.3,1.45,.5,1)" }),
        play(art, [{ opacity: 0 }, { opacity: 1, offset: 0.45 }, { opacity: 1 }], timing),
      ];
    }));
  }
  function liftOff(pieces) {
    return Promise.all(pieces.flatMap(({ pop, art }, i) => {
      const timing = { duration: 300, delay: i * 22, fill: "both", easing: "ease-in" };
      return [
        play(pop, [{ transform: "none" }, { transform: "translateZ(70px) translateY(-26px)" }], timing),
        play(art, [{ opacity: 1 }, { opacity: 0 }], timing),
      ];
    }));
  }

  // ---------------------------------------------------------------- chapters
  function step(direction) {
    const to = index + direction;
    if (busy) {
      if (!intro.running) { pending = direction; return; }
      finishIntro();
    }
    if (to < 0 || to >= CHAPTERS.length) return;
    const wait = reducedQuery.matches ? 0 : STEP_GAP_MS - (performance.now() - lastStep);
    if (wait > 0) { busy = true; pending = direction; later(release, wait); return; }
    lastStep = performance.now();
    if (reducedQuery.matches) { index = to; settle(); return; }
    change(to);
  }
  function release() {
    busy = false;
    const direction = pending;
    pending = 0;
    if (direction) step(direction);
  }
  /** Everything in its finished state for the current chapter. */
  function settle() {
    stopAnimations();
    writeCopy();
    show(index);
    showReveal(index);
    showItems(index);
    if (!pointer) moveTarget(CHAPTERS[index].rest);
  }

  let run = 0;
  async function change(to) {
    const token = (run += 1);
    const from = index;
    busy = true;
    index = to;
    writeCopy();
    await liftOff(groups[from].pieces);
    if (token !== run) return;
    // The sheets are a stack: going on pulls the top one off to the right, going back lays it on again.
    const forward = to > from;
    const moving = sheets[forward ? from : to];
    leaf.append(moving);
    moving.classList.remove("hidden");
    leaf.classList.remove("hidden");
    sheets[forward ? to : from].classList.remove("hidden");
    showItems(to);
    groups[to].group.classList.add("hidden");
    later(() => { if (token !== run) return; showReveal(to); if (!pointer) moveTarget(CHAPTERS[to].rest); }, SLIDE_MS / 2);
    const away = { transform: "translateZ(2px) translate(1120px, -60px) rotate(5deg)", opacity: 0 };
    const over = { transform: "translateZ(2px) translate(840px, -45px) rotate(3.8deg)", opacity: 1, offset: forward ? 0.75 : 0.25 };
    const flat = { transform: "translateZ(2px)", opacity: 1 };
    await play(leaf, forward ? [flat, over, away] : [away, over, flat], { duration: SLIDE_MS, easing: forward ? "cubic-bezier(.5,0,.6,1)" : "cubic-bezier(.3,0,.3,1)", fill: "both" });
    if (token !== run) return;
    settle();
    await drop(groups[to].pieces);
    if (token === run) release();
  }

  // ---------------------------------------------------------------- intro
  const intro = { running: false, failsafe: 0 };
  async function startIntro() {
    intro.running = true;
    busy = true;
    root.classList.add("lens-off");
    intro.failsafe = later(finishIntro, FAILSAFE_MS);
    const rise = [{ opacity: 0, transform: "translateY(22px)", filter: "blur(8px)" }, { opacity: 1, transform: "none", filter: "blur(0)" }];
    play(find(".hero-title"), rise, { duration: 700 });
    play(copy, rise, { duration: 700, delay: 160 });
    play(find(".hero-controls"), rise, { duration: 700, delay: 260 });
    play(flight, [{ opacity: 0, transform: "translate(160px, 120px) scale(.86)" }, { opacity: 1, offset: 0.5 }, { opacity: 1, transform: "none" }], { duration: 1100, delay: 150 });
    await drop([...persistent.pieces, ...groups[0].pieces], 1150);
    if (intro.running) finishIntro();
  }
  function finishIntro() {
    if (!intro.running) return;
    intro.running = false;
    cancelTimer(intro.failsafe);
    stopAnimations();
    enableLens();
    release();
  }
  function enableLens() {
    root.classList.remove("lens-off");
    lensReady = true;
    wake();
  }

  // ---------------------------------------------------------------- frame loop
  let frame = 0;
  let last = 0;
  let still = 0;
  function resetSprings() {
    springs = { x: spring(tilt.x, 40, 11), y: spring(tilt.y, 40, 11), u: spring(lensAt.u, 120, 20), v: spring(lensAt.v, 120, 20), r: spring(lensAt.r, 80, 16) };
  }
  function wake() {
    still = 0;
    if (frame || reducedQuery.matches || !visible || document.hidden) return;
    last = performance.now();
    frame = requestAnimationFrame(tick);
  }
  function sleep() { cancelAnimationFrame(frame); frame = 0; }
  function aim() {
    if (!pointer || !lensReady) return;
    const [u, v] = unproject(...toStage(pointer, stage), LENS.zL);
    const inside = u > LENS_MARGIN && v > LENS_MARGIN && u < W - LENS_MARGIN && v < H - LENS_MARGIN;
    if (inside) { cancelTimer(returnTimer); returnTimer = 0; target = [u, v]; } else goHome();
  }
  function goHome() {
    if (!returnTimer) returnTimer = later(() => { returnTimer = 0; moveTarget(CHAPTERS[index].rest); }, LENS_RETURN_MS);
  }
  function moveTarget(point) {
    target = [...point];
    if (reducedQuery.matches) { Object.assign(lensAt, { u: point[0], v: point[1], r: angleFor(point[0]) }); drawLens(); } else wake();
  }
  function tick(now) {
    const dt = (now - last) / 1000;
    last = now;
    let goalX = 0;
    let goalY = 0;
    if (pointer && !stacked) {
      const box = root.getBoundingClientRect();
      goalX = -((pointer.clientY - box.top) / box.height - 0.5) * TILT.x;
      goalY = ((pointer.clientX - box.left) / box.width - 0.5) * TILT.y;
    }
    const before = [tilt.x, tilt.y, lensAt.u, lensAt.v, lensAt.r];
    tilt.x = springs.x(goalX, dt);
    tilt.y = springs.y(goalY, dt);
    applyPose(obj);
    aim();
    lensAt.u = springs.u(target[0], dt);
    lensAt.v = springs.v(target[1], dt);
    lensAt.r = springs.r(angleFor(target[0]), dt);
    drawLens();
    // Nothing moving for half a second: stop drawing until the next event.
    const moved = [tilt.x, tilt.y, lensAt.u, lensAt.v, lensAt.r].some((value, i) => Math.abs(value - before[i]) > 0.0008);
    still = moved ? 0 : still + dt;
    frame = still > 0.5 ? 0 : requestAnimationFrame(tick);
  }

  // ---------------------------------------------------------------- input
  function follow(event) {
    pointer = { clientX: event.clientX, clientY: event.clientY };
    if (reducedQuery.matches) { aim(); if (!returnTimer) moveTarget(target); } else wake();
  }
  function leave() { pointer = null; goHome(); wake(); }
  listen(root, "pointermove", (event) => { if (event.pointerType === "mouse" || event.buttons) { if (event.pointerType === "mouse" || !swipe) follow(event); } });
  listen(root, "pointerdown", (event) => {
    if (event.pointerType === "mouse") return;
    if (obj.contains(event.target)) follow(event);
    else if (!event.target.closest("form, button")) swipe = { x: event.clientX, y: event.clientY };
  });
  listen(root, "pointerup", (event) => {
    if (event.pointerType === "mouse") return;
    if (swipe) {
      const dx = event.clientX - swipe.x;
      if (Math.abs(dx) > SWIPE_PX && Math.abs(dx) > Math.abs(event.clientY - swipe.y)) step(dx < 0 ? 1 : -1);
      swipe = null;
    } else leave();
  });
  listen(root, "pointercancel", () => { swipe = null; leave(); });
  listen(root, "pointerleave", (event) => { if (event.pointerType === "mouse") leave(); });
  listen(previous, "click", () => step(-1));
  listen(next, "click", () => step(1));
  listen(document, "keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key) || event.ctrlKey || event.metaKey || event.altKey) return;
    if (ratio < 0.5 || event.target.closest?.("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    step(event.key === "ArrowRight" ? 1 : -1);
  });
  listen(document, "visibilitychange", () => (document.hidden ? sleep() : wake()));
  listen(reducedQuery, "change", () => {
    finishIntro();
    run += 1;
    pending = 0;
    settle();
    release();
    rest();
  });

  // ---------------------------------------------------------------- size
  function measure() {
    const { width, height } = root.getBoundingClientRect();
    if (!width) return;
    const screen = Math.min(innerHeight, height);
    stacked = width <= 820 || width / innerHeight < 1.15 || innerHeight < 600;
    root.classList.toggle("stacked", stacked);
    const unit = stacked ? 1 : Math.min(width / FRAME.w, screen / FRAME.h);
    root.classList.toggle("compact", unit < 0.8);
    root.style.setProperty("--u", unit.toFixed(4));
    if (stacked) root.style.setProperty("--stage-scale", (flight.clientWidth / 1020).toFixed(4));
    wake();
  }
  const resize = new ResizeObserver(measure);
  const watch = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    ratio = Math.max(entry.intersectionRatio, entry.intersectionRect.height / innerHeight);
    if (visible) wake(); else sleep();
  }, { threshold: [0, 0.25, 0.5, 0.75, 1] });

  function rest() {
    Object.assign(tilt, { x: 0, y: 0 });
    Object.assign(lensAt, { u: target[0], v: target[1], r: angleFor(target[0]) });
    resetSprings();
    applyPose(obj);
    drawLens();
    wake();
  }

  root.classList.add("live");
  measure();
  settle();
  rest();
  resize.observe(root);
  watch.observe(root);
  if (introSeen || reducedQuery.matches) enableLens(); else startIntro();
  introSeen = true;

  return {
    destroy() {
      run += 1;
      intro.running = false;
      events.abort();
      resize.disconnect();
      watch.disconnect();
      sleep();
      for (const id of timers) clearTimeout(id);
      stopAnimations();
      stage.remove();
      root.classList.remove("live", "lens-off", "stacked", "compact");
    },
  };
}
