// Projection for the sign-in hero: the exact maths behind the CSS 3D pose, so
// the lens stays under the cursor. Pure apart from writing styles; tested with node --test.
export const W = 900;                          // object size
export const H = 605;
export const CX = 529, CY = 296;               // object centre inside the stage
export const POSE = { rx: 14, ry: 12, rz: -5, s: 0.98, P: 1600 };
export const tilt = { x: 0, y: 0 };            // live tilt in degrees
export const REST = { x: 0, y: 0 };
const rad = d => d * Math.PI / 180;

export function mountPose(stage, obj) {
  stage.style.perspective = POSE.P + 'px';
  stage.style.perspectiveOrigin = `${CX}px ${CY}px`;   // must equal the object centre
  Object.assign(obj.style, {
    position: 'absolute', width: W + 'px', height: H + 'px',
    left: CX - W / 2 + 'px', top: CY - H / 2 + 'px',
    transformOrigin: '50% 50%', transformStyle: 'preserve-3d'
  });
}
export function applyPose(obj, t = tilt) {
  obj.style.transform = `rotateZ(${POSE.rz}deg) rotateX(${POSE.rx + t.x}deg) ` +
    `rotateY(${POSE.ry + t.y}deg) scale3d(${POSE.s},${POSE.s},${POSE.s})`;
}
// Rotation matrix for rotateZ * rotateX * rotateY, scale included
function matrix(t) {
  const a = rad(POSE.ry + t.y), b = rad(POSE.rx + t.x), c = rad(POSE.rz), s = POSE.s;
  const ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b),
        cc = Math.cos(c), sc = Math.sin(c);
  return [
    [cc * ca - sc * sb * sa, -sc * cb, cc * sa + sc * sb * ca],
    [sc * ca + cc * sb * sa,  cc * cb, sc * sa - cc * sb * ca],
    [-cb * sa,                sb,      cb * ca]
  ].map(r => r.map(v => v * s));
}
// Object point (u, v) at height z -> stage pixels
export function project(u, v, z = 0, t = tilt) {
  const m = matrix(t), x = u - W / 2, y = v - H / 2;
  const [X, Y, Z] = m.map(r => r[0] * x + r[1] * y + r[2] * z);
  const k = POSE.P / (POSE.P - Z);
  return [CX + X * k, CY + Y * k];
}
// Stage pixels -> object point at height z (exact, no iteration)
export function unproject(sx, sy, z = 0, t = tilt) {
  const m = matrix(t), P = POSE.P, X = sx - CX, Y = sy - CY;
  const a = P * m[0][0] + X * m[2][0], b = P * m[0][1] + X * m[2][1],
        c = P * m[1][0] + Y * m[2][0], d = P * m[1][1] + Y * m[2][1],
        e = X * P - z * (P * m[0][2] + X * m[2][2]),
        f = Y * P - z * (P * m[1][2] + Y * m[2][2]), det = a * d - b * c;
  return [(e * d - b * f) / det + W / 2, (a * f - e * c) / det + H / 2];
}
// Pointer event -> stage pixels, whatever the current scale
export function toStage(e, stage) {
  const r = stage.getBoundingClientRect();
  return [(e.clientX - r.left) * stage.offsetWidth / r.width,
          (e.clientY - r.top) * stage.offsetHeight / r.height];
}
// Float an item at height z while it still appears over surface point (x, y).
// Call once with the REST pose: recomputing it during tilt would cancel the parallax.
export function placeItem(el, { x, y, w, h, r = 0, z = 0 }) {
  const [u, v] = unproject(...project(x, y, 0, REST), z, REST);
  Object.assign(el.style, {
    position: 'absolute', width: w + 'px', height: h + 'px',
    left: u - w / 2 + 'px', top: v - h / 2 + 'px',
    transform: `translateZ(${z}px) rotate(${r}deg)`
  });
}
// Spring: returns a function to call once per frame, dt in seconds
export function spring(value, stiffness, damping) {
  let vel = 0;
  return (target, dt) => {
    dt = Math.min(dt, 0.05);
    vel += ((target - value) * stiffness - vel * damping) * dt;
    return (value += vel * dt);
  };
}
// Lens: ring centre at (u, v), height zL, rotated r degrees.
// ring = [x, y] of the ring centre inside the holder; R = glass radius.
export function placeLens(holder, glass, inner, u, v, r, { ring, R, zL = 44, mag = 1.65 }) {
  const [pu, pv] = unproject(...project(u, v, zL), 0);  // surface point behind the glass
  holder.style.transformOrigin = `${ring[0]}px ${ring[1]}px`;
  holder.style.left = u - ring[0] + 'px';
  holder.style.top = v - ring[1] + 'px';
  holder.style.transform = `translateZ(${zL}px) rotate(${r}deg)`;
  glass.style.transform = `rotate(${-r}deg)`;           // keeps the content upright
  inner.style.transform = `translate(${R - pu * mag}px, ${R - pv * mag}px)`;
}
