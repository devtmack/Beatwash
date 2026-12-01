/* SPDX-License-Identifier: GPL-3.0-or-later */
// Beatwash Stage view: the rig in 3D, lit by the exact DMX frames the cable receives.
//
// Every fixture is drawn as a model of its kind (PAR, LED bar, moving head, laser, fog...)
// and placed where it sits in the room. Drag a fixture to move it. Positions save to the
// show, and the engine runs chases, waves and mover fans in that left-to-right order.
//
// Nothing here changes DMX output except saving positions and the Flash button. The view
// only reads frames, so it can never be the reason the lights misbehave.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";

const BW = window.Beatwash;
const ICONS = window.BeatwashIcons;
const DEG = Math.PI / 180;

// ---------------------------------------------------------------------------- settings
const PREFS_KEY = "beatwash.stage";
// One render mode: soft light pools, no bloom (the old high-detail mode looked blown out).
const prefs = Object.assign({haze: 0.35, labels: true, edit: true, view: "front"}, readPrefs());
delete prefs.detail;
function readPrefs() { try { return JSON.parse(localStorage.getItem(PREFS_KEY) || "{}"); } catch (e) { return {}; } }
function savePrefs() { try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (e) { /* private mode */ } }

// How each kind of fixture is drawn and where it goes until someone places it.
const KIND = {
  par:         {beam: 25, mount: "truss"},
  bar:         {beam: 30, mount: "floor"},
  wash:        {beam: 30, mount: "truss"},
  moving_head: {beam: 13, mount: "truss", mover: true, pan: 540, tilt: 270},
  scanner:     {beam: 9,  mount: "truss", mover: true, pan: 90, tilt: 60},
  strobe:      {beam: 100, mount: "truss"},
  blinder:     {beam: 60, mount: "truss"},
  laser:       {beam: 0,  mount: "truss"},
  fog:         {beam: 0,  mount: "floor"},
  hazer:       {beam: 0,  mount: "floor"},
  effect:      {beam: 7,  mount: "truss"},
  matrix:      {beam: 70, mount: "truss"},
  dimmer:      {beam: 20, mount: "truss"},
  generic:     {beam: 30, mount: "truss"},
};
const DEFAULT_TILT = {truss: 38, stand: 20, floor: -65};   // degrees below level
const MOUNT_LABEL = {truss: "Truss", stand: "Stand", floor: "Floor"};
const BEAM_LEN = 16;

// ---------------------------------------------------------------------------- DOM
const root = document.getElementById("v-stage");
let ui = null, inited = false, running = false;
// Another view (the setup wizard, the effect editor) can borrow the stage: mount() moves it
// into that view's box, unmount() puts it back on the Stage tab.
let host = null;

function h(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function buildUI() {
  root.textContent = "";
  const sec = h("section", "s3 bw");
  sec.setAttribute("aria-label", "Stage in 3D");
  const bar = h("div", "s3-bar");
  const views = h("div", "s3-group bw-keys");
  views.setAttribute("role", "group"); views.setAttribute("aria-label", "Camera");
  [["front", "Front"], ["top", "Top"], ["side", "Side"], ["dj", "DJ"]].forEach(([k, label]) => {
    const b = h("button", "bw-key small", label); b.dataset.view = k; b.onclick = () => setView(k, true); views.appendChild(b);
  });
  const edit = h("button", "bw-key small", "Move fixtures"); edit.onclick = () => { prefs.edit = !prefs.edit; savePrefs(); syncBar(); };
  const labels = h("button", "bw-key small", "Labels"); labels.onclick = () => { prefs.labels = !prefs.labels; savePrefs(); syncBar(); };
  const hazeBox = h("label", "s3-haze");
  hazeBox.appendChild(h("span", "bw-caption", "Haze"));
  const haze = document.createElement("input");
  haze.className = "bw-fader";
  haze.type = "range"; haze.min = "0"; haze.max = "100"; haze.value = String(Math.round(prefs.haze * 100));
  haze.setAttribute("aria-label", "Haze in the room");
  haze.oninput = () => { prefs.haze = haze.value / 100; savePrefs(); };
  hazeBox.appendChild(haze);
  bar.append(views, edit, labels, hazeBox);

  const wrap = h("div", "s3-wrap bw-screen");
  const canvasBox = h("div", "s3-canvas");
  const labelsLayer = h("div", "s3-labels");
  const toast = h("div", "s3-toast bw-banner green"); toast.hidden = true;
  const foot = h("div", "s3-foot");
  const order = h("span", "s3-order");
  const fps = h("span", "s3-fps bw-caption");
  foot.append(order, fps);
  const help = h("div", "s3-help bw-caption");
  // With no fixtures yet, say so in the room and point to where they get added.
  const empty = h("div", "s3-empty bw-panel"); empty.hidden = true;
  empty.append(h("h3", "", "No fixtures yet"),
    h("p", "s3-note", "Add your lights on the Patch page. They show up here, ready to drag to where they really are."));
  const addLink = h("a", "bw-key", "Add fixtures"); addLink.href = "#patch";
  empty.appendChild(addLink);
  wrap.append(canvasBox, labelsLayer, toast, help, empty, foot);

  const insp = h("aside", "s3-insp bw-screen");
  insp.setAttribute("aria-label", "Selected fixture");
  sec.append(bar, wrap, insp);
  root.appendChild(sec);
  ui = {sec, bar, views, edit, labels, haze, wrap, canvasBox, labelsLayer, toast, foot, order, fps, insp, help, empty};
  syncBar();
}

function syncBar() {
  if (!ui) return;
  ui.views.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === prefs.view)));
  ui.edit.setAttribute("aria-pressed", String(prefs.edit));
  ui.labels.setAttribute("aria-pressed", String(prefs.labels));
  ui.labelsLayer.hidden = !prefs.labels;
  const touch = matchMedia("(pointer: coarse)").matches;
  ui.help.textContent = prefs.edit
    ? (touch ? "Tap a fixture, then drag it to move it. Drag the room to look around, pinch to zoom."
      : "Drag a fixture to move it, Shift-drag to raise it. Arrow keys nudge it, R turns it. Drag the room to look around.")
    : (touch ? "Fixtures are locked. Drag to look around, pinch to zoom."
      : "Fixtures are locked. Drag to look around, right-drag to pan, scroll to zoom.");
  ui.sec.classList.toggle("locked", !prefs.edit);
}

let toastTimer = 0;
function toast(msg, bad) {
  if (!ui) return;
  ui.toast.textContent = msg; ui.toast.hidden = false;
  ui.toast.classList.toggle("red", !!bad); ui.toast.classList.toggle("green", !bad);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { ui.toast.hidden = true; }, bad ? 6000 : 2200);
}

// ---------------------------------------------------------------------------- three.js scene
let renderer, scene, camera, controls, pmrem;
let venue = null;           // room geometry, rebuilt when the stage size changes
let stage = {width: 8, depth: 5, truss_height: 3.2, truss_y: 0.85};
let fixtures = [];          // built fixture objects
let byId = {};
let selected = null;        // fixture id
let builtKey = "";
let dragging = null;
let fogMass = 0, hazeAir = 0;
const clock = new THREE.Clock();
const tmpV = new THREE.Vector3(), tmpV2 = new THREE.Vector3(), tmpQ = new THREE.Quaternion();

const MAT = {};
function materials() {
  // Real fixtures are black, but pure black vanishes against the black room, so bodies are a
  // dark grey that still reads as a shape on the screen.
  MAT.body = new THREE.MeshStandardMaterial({color: 0x2c2f35, metalness: 0.45, roughness: 0.42});
  MAT.bodyDark = new THREE.MeshStandardMaterial({color: 0x0f1012, metalness: 0.3, roughness: 0.55});
  MAT.yoke = new THREE.MeshStandardMaterial({color: 0x3a3e46, metalness: 0.6, roughness: 0.35});
  MAT.fins = new THREE.MeshStandardMaterial({color: 0x3c3f46, metalness: 0.7, roughness: 0.3});
  MAT.truss = new THREE.MeshStandardMaterial({color: 0xc3c7ce, metalness: 0.92, roughness: 0.28});
  MAT.trussDark = new THREE.MeshStandardMaterial({color: 0x30333a, metalness: 0.6, roughness: 0.5});
  MAT.stand = new THREE.MeshStandardMaterial({color: 0x15161a, metalness: 0.5, roughness: 0.4});
  MAT.lensOff = new THREE.MeshStandardMaterial({color: 0x0b0c10, metalness: 0.2, roughness: 0.08});
  MAT.glass = new THREE.MeshStandardMaterial({color: 0x1a2030, metalness: 0.1, roughness: 0.05, transparent: true, opacity: 0.55});
  MAT.mirror = new THREE.MeshStandardMaterial({color: 0x9aa0aa, metalness: 1, roughness: 0.05});
  MAT.proxy = new THREE.MeshBasicMaterial({visible: false});
}

function init() {
  if (inited) return;
  inited = true;
  buildUI();
  materials();
  renderer = new THREE.WebGLRenderer({antialias: true, powerPreference: "high-performance"});
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  ui.canvasBox.appendChild(renderer.domElement);
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x030406);     // --bw-screen
  scene.fog = new THREE.FogExp2(0x030406, 0.028);
  pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = 0.2;
  scene.add(new THREE.HemisphereLight(0x8090b0, 0x050506, 0.18));
  camera = new THREE.PerspectiveCamera(42, 1, 0.05, 200);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.maxPolarAngle = 88 * DEG;
  controls.minDistance = 1.5;
  controls.maxDistance = 45;
  controls.addEventListener("start", () => { if (camAnim) camAnim = null; });
  beamFX.init();
  fogFX.init();
  new ResizeObserver(resize).observe(ui.canvasBox);
  // Fit the view between the header and the fixed kill bar, whatever their heights.
  const killbar = document.querySelector(".killbar");
  const fit = new ResizeObserver(fitToWindow);
  if (killbar) fit.observe(killbar);
  fit.observe(document.querySelector("header") || document.body);
  window.addEventListener("resize", fitToWindow);
  fitToWindow();
  bindPointer();
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.25));
  fogFX.setCapacity(160);
  resize();
  rebuild(true);
  setView(prefs.view, false);
  BW.onLoad(() => rebuild(false));
}

function fitToWindow() {
  if (host) return;              // a borrowed stage keeps the height its host view gives it
  const killbar = document.querySelector(".killbar");
  const kh = killbar ? killbar.getBoundingClientRect().height : 0;
  document.documentElement.style.setProperty("--killbar-h", Math.ceil(kh) + "px");
  if (!ui || !ui.sec.offsetParent) return;
  const top = ui.sec.getBoundingClientRect().top + window.scrollY;
  ui.sec.style.setProperty("--s3-h", Math.max(420, Math.floor(window.innerHeight - top - kh)) + "px");
}

function resize() {
  const w = ui.canvasBox.clientWidth, hgt = ui.canvasBox.clientHeight;
  if (!w || !hgt) return;
  renderer.setSize(w, hgt, false);
  camera.aspect = w / hgt;
  camera.updateProjectionMatrix();
}

// ---------------------------------------------------------------------------- camera
let camAnim = null;
function viewPose(k) {
  const W = stage.width, D = stage.depth, H = stage.truss_height;
  const booth = boothZ();
  switch (k) {
    case "top": return {pos: [0, Math.max(W, D) * 1.45 + 4, D * 0.12 + 0.01], target: [0, 0, 0]};
    case "side": return {pos: [W * 0.5 + 6, H + 1.6, D * 0.5 + 1.5], target: [0, H * 0.45, -D * 0.15]};
    case "dj": return {pos: [0, 1.75, booth - 0.75], target: [0, 1.2, D * 0.5 + 6]};
    default: return {pos: [0, 1.7, D * 0.5 + Math.max(5.2, W * 0.7)], target: [0, H * 0.5, -D * 0.15]};
  }
}
function setView(k, animate) {
  prefs.view = k; savePrefs(); syncBar();
  const p = viewPose(k);
  if (!animate) {
    camera.position.set(...p.pos); controls.target.set(...p.target); controls.update(); camAnim = null;
    return;
  }
  camAnim = {t: 0, fromPos: camera.position.clone(), fromTarget: controls.target.clone(),
    toPos: new THREE.Vector3(...p.pos), toTarget: new THREE.Vector3(...p.target)};
}
// Turn the camera to a fixture picked from the list and come in close enough to see it.
function focusOn(fid) {
  const fx = byId[fid];
  if (!fx) return;
  const target = fx.root.getWorldPosition(new THREE.Vector3());
  const back = camera.position.clone().sub(controls.target);
  back.setLength(Math.min(back.length(), 3.5));
  camAnim = {t: 0, fromPos: camera.position.clone(), fromTarget: controls.target.clone(),
    toPos: target.clone().add(back), toTarget: target};
}
function stepCamera(dt) {
  if (!camAnim) return;
  camAnim.t = Math.min(1, camAnim.t + dt / 0.7);
  const e = camAnim.t < 0.5 ? 4 * camAnim.t ** 3 : 1 - (-2 * camAnim.t + 2) ** 3 / 2;
  camera.position.lerpVectors(camAnim.fromPos, camAnim.toPos, e);
  controls.target.lerpVectors(camAnim.fromTarget, camAnim.toTarget, e);
  if (camAnim.t >= 1) camAnim = null;
}

// ---------------------------------------------------------------------------- the room
function trussZ() { return (0.5 - stage.truss_y) * stage.depth; }
function boothZ() { return (0.5 - 0.5) * stage.depth - stage.depth * 0.05; }
function backZ() { return -stage.depth * 0.5 - 0.35; }

function canvasTexture(w, hgt, draw) {
  const c = document.createElement("canvas"); c.width = w; c.height = hgt;
  draw(c.getContext("2d"), w, hgt);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function buildVenue() {
  if (venue) { scene.remove(venue); disposeTree(venue); }
  venue = new THREE.Group();
  const W = stage.width, D = stage.depth, H = stage.truss_height;

  // Floor: dark, slightly glossy, so beams leave pools and the truss reflects.
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(90, 90),
    new THREE.MeshStandardMaterial({color: 0x0c0d10, roughness: 0.38, metalness: 0.15}));
  floor.rotation.x = -Math.PI / 2;
  venue.add(floor);

  // Stage area: a dark deck outline with white spike marks at the corners and centre.
  const deck = new THREE.Mesh(new THREE.PlaneGeometry(W, D), new THREE.MeshStandardMaterial({color: 0x111216, roughness: 0.6}));
  deck.rotation.x = -Math.PI / 2; deck.position.y = 0.002;
  venue.add(deck);
  const edge = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(W, 0.001, D)),
    new THREE.LineBasicMaterial({color: 0x3a3d45}));
  edge.position.y = 0.004;
  venue.add(edge);
  // 1 m grid on the deck, so a drag (10 cm steps) reads against real distances
  const grid = [];
  for (let x = Math.ceil(-W / 2 + 0.01); x <= W / 2 - 0.01; x++) grid.push(x, 0, -D / 2, x, 0, D / 2);
  for (let z = Math.ceil(-D / 2 + 0.01); z <= D / 2 - 0.01; z++) grid.push(-W / 2, 0, z, W / 2, 0, z);
  const gridGeo = new THREE.BufferGeometry();
  gridGeo.setAttribute("position", new THREE.Float32BufferAttribute(grid, 3));
  const lines = new THREE.LineSegments(gridGeo, new THREE.LineBasicMaterial({color: 0x4a525c, transparent: true, opacity: 0.35}));
  lines.position.y = 0.003;
  venue.add(lines);
  const tape = new THREE.MeshBasicMaterial({color: 0x7d8089});
  [[-W / 2, D / 2], [W / 2, D / 2], [0, D / 2], [-W / 2, -D / 2], [W / 2, -D / 2]].forEach(([x, z]) => {
    const t = new THREE.Mesh(new THREE.PlaneGeometry(0.22, 0.03), tape);
    t.rotation.x = -Math.PI / 2; t.position.set(x, 0.006, z); venue.add(t);
    const t2 = t.clone(); t2.rotation.z = Math.PI / 2; venue.add(t2);
  });

  // Backdrop: a black drape with folds, which catches uplights the way real fabric does.
  const drapeTex = canvasTexture(512, 8, (g, w, hgt) => {
    for (let x = 0; x < w; x++) {
      const v = 0.5 + 0.5 * Math.sin(x / w * Math.PI * 2 * 46) * (0.75 + 0.25 * Math.sin(x * 0.37));
      const c = Math.round(22 + 26 * v);
      g.fillStyle = `rgb(${c},${c},${c + 3})`; g.fillRect(x, 0, 1, hgt);
    }
  });
  drapeTex.wrapS = THREE.RepeatWrapping; drapeTex.repeat.set(Math.max(1, W / 6), 1);
  const drape = new THREE.Mesh(new THREE.PlaneGeometry(W + 8, 7.5),
    new THREE.MeshStandardMaterial({color: 0x2a2b30, map: drapeTex, roughness: 0.95}));
  drape.position.set(0, 3.75, backZ());
  venue.add(drape);

  venue.add(buildTruss(W, H, trussZ()));
  venue.add(buildBooth(boothZ()));
  [-1, 1].forEach(s => venue.add(buildSpeaker(s * (W / 2 + 0.75), D / 2 - 0.2)));
  scene.add(venue);
}

// Box truss: four chords with zig-zag lacing, drawn with instancing so it stays cheap.
function buildTruss(W, H, z) {
  const g = new THREE.Group();
  const SIDE = 0.29, half = SIDE / 2;
  const towerX = W / 2 - 0.35;
  const chords = [], laces = [];
  function segment(list, a, b) { list.push([a.clone(), b.clone()]); }
  function boxRun(a, b, axisUp) {
    const dir = b.clone().sub(a), len = dir.length();
    dir.normalize();
    const side1 = axisUp ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
    const side2 = new THREE.Vector3().crossVectors(dir, side1).normalize();
    const corners = [[1, 1], [1, -1], [-1, -1], [-1, 1]].map(([u, v]) =>
      side1.clone().multiplyScalar(u * half).add(side2.clone().multiplyScalar(v * half)));
    corners.forEach(c => segment(chords, a.clone().add(c), b.clone().add(c)));
    const n = Math.max(1, Math.round(len / SIDE));
    for (let i = 0; i < n; i++) {
      const p0 = a.clone().addScaledVector(dir, len * i / n), p1 = a.clone().addScaledVector(dir, len * (i + 1) / n);
      for (let k = 0; k < 4; k++) {
        const c0 = corners[k], c1 = corners[(k + 1) % 4];
        if (i % 2) segment(laces, p0.clone().add(c0), p1.clone().add(c1));
        else segment(laces, p0.clone().add(c1), p1.clone().add(c0));
      }
    }
  }
  [-1, 1].forEach(s => boxRun(new THREE.Vector3(s * towerX, 0.05, z), new THREE.Vector3(s * towerX, H + half, z), false));
  boxRun(new THREE.Vector3(-towerX - half, H, z), new THREE.Vector3(towerX + half, H, z), true);
  function instanced(list, r, mat) {
    const geo = new THREE.CylinderGeometry(r, r, 1, 8, 1, false);
    const mesh = new THREE.InstancedMesh(geo, mat, list.length);
    const m = new THREE.Matrix4(), up = new THREE.Vector3(0, 1, 0);
    list.forEach(([a, b], i) => {
      const d = b.clone().sub(a), len = d.length();
      tmpQ.setFromUnitVectors(up, d.normalize());
      m.compose(a.clone().add(b).multiplyScalar(0.5), tmpQ, new THREE.Vector3(1, len, 1));
      mesh.setMatrixAt(i, m);
    });
    return mesh;
  }
  g.add(instanced(chords, 0.024, MAT.truss));
  g.add(instanced(laces, 0.009, MAT.truss));
  [-1, 1].forEach(s => {
    const base = new THREE.Mesh(new THREE.BoxGeometry(0.75, 0.04, 0.75), MAT.trussDark);
    base.position.set(s * towerX, 0.02, z); g.add(base);
    const top = new THREE.Mesh(new THREE.BoxGeometry(SIDE + 0.06, SIDE + 0.06, SIDE + 0.06), MAT.trussDark);
    top.position.set(s * towerX, H, z); g.add(top);
  });
  return g;
}

// A DJ booth with a white scrim facade (it glows when an uplight hits it), a generic
// two-deck controller and a laptop.
function buildBooth(z) {
  const g = new THREE.Group();
  const facade = new THREE.Mesh(new THREE.BoxGeometry(1.9, 0.98, 0.62),
    new THREE.MeshStandardMaterial({color: 0x9a9ca3, roughness: 1, metalness: 0}));
  facade.position.set(0, 0.49, z); g.add(facade);
  const top = new THREE.Mesh(new THREE.BoxGeometry(1.95, 0.04, 0.68), MAT.bodyDark);
  top.position.set(0, 1.0, z); g.add(top);
  const unit = new THREE.Mesh(new THREE.BoxGeometry(0.78, 0.07, 0.44), MAT.body);
  unit.position.set(0, 1.055, z - 0.05); g.add(unit);
  const jogMat = new THREE.MeshStandardMaterial({color: 0x2a2c31, metalness: 0.8, roughness: 0.25});
  [-0.23, 0.23].forEach(x => {
    const jog = new THREE.Mesh(new THREE.CylinderGeometry(0.085, 0.085, 0.02, 32), jogMat);
    jog.position.set(x, 1.1, z - 0.08); g.add(jog);
  });
  const screen = new THREE.Mesh(new THREE.PlaneGeometry(0.16, 0.09),
    new THREE.MeshBasicMaterial({color: 0x2d4f8a, toneMapped: false}));
  screen.rotation.x = -Math.PI / 2 + 0.5; screen.position.set(0, 1.12, z - 0.17); g.add(screen);
  const lap = new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.012, 0.24), MAT.bodyDark);
  lap.position.set(0.65, 1.03, z - 0.05); g.add(lap);
  const lid = new THREE.Mesh(new THREE.PlaneGeometry(0.34, 0.22), new THREE.MeshBasicMaterial({color: 0x101828, toneMapped: false}));
  lid.position.set(0.65, 1.14, z - 0.17); lid.rotation.x = -0.25; g.add(lid);
  return g;
}

function buildSpeaker(x, z) {
  const g = new THREE.Group();
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.018, 0.018, 1.3, 10), MAT.stand);
  pole.position.set(x, 0.65, z); g.add(pole);
  tripod(g, x, z, 0.4);
  const box = new THREE.Mesh(new THREE.BoxGeometry(0.38, 0.62, 0.36), MAT.bodyDark);
  box.position.set(x, 1.62, z); g.add(box);
  const grille = new THREE.Mesh(new THREE.PlaneGeometry(0.34, 0.58), new THREE.MeshStandardMaterial({color: 0x08090a, roughness: 0.9}));
  grille.position.set(x, 1.62, z + 0.181); g.add(grille);
  return g;
}

function tripod(g, x, z, r) {
  for (let i = 0; i < 3; i++) {
    const a = i * Math.PI * 2 / 3 + 0.5;
    const leg = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.62, 6), MAT.stand);
    leg.position.set(x + Math.cos(a) * r * 0.5, 0.25, z + Math.sin(a) * r * 0.5);
    leg.lookAt(x, 0.55, z); leg.rotateX(Math.PI / 2);
    g.add(leg);
  }
}

function disposeTree(o) {
  o.traverse(n => {
    if (n.geometry) n.geometry.dispose();
    if (n.material && n.material !== MAT.proxy && !Object.values(MAT).includes(n.material)) {
      (Array.isArray(n.material) ? n.material : [n.material]).forEach(m => m.dispose());
    }
  });
}

// ---------------------------------------------------------------------------- beams
// Fake volumetric beams: an open cone, added on top of the scene, brightest where you look
// across it and fading with distance. Cut off at the floor and the back wall.
const beamFX = {
  vert: `
    uniform float uLen;
    varying float vAlong; varying vec3 vWorld; varying vec3 vN; varying vec3 vV;
    void main() {
      vAlong = position.z / uLen;
      vec4 w = modelMatrix * vec4(position, 1.0);
      vWorld = w.xyz;
      vec4 mv = viewMatrix * w;
      vN = normalize(normalMatrix * normal);
      vV = normalize(-mv.xyz);
      gl_Position = projectionMatrix * mv;
    }`,
  frag: `
    uniform vec3 uColor; uniform float uLevel; uniform float uHaze; uniform float uBack;
    varying float vAlong; varying vec3 vWorld; varying vec3 vN; varying vec3 vV;
    void main() {
      if (vWorld.y < 0.0 || vWorld.z < uBack) discard;
      float edge = abs(dot(normalize(vN), normalize(vV)));
      edge = mix(0.3, 1.0, edge * edge * (3.0 - 2.0 * edge));
      float fade = pow(max(0.0, 1.0 - vAlong), 2.4) * smoothstep(0.0, 0.02, vAlong);
      float ground = smoothstep(0.0, 0.25, vWorld.y);
      float a = uLevel * uHaze * fade * edge * ground;
      gl_FragColor = vec4(uColor * a, 1.0);
    }`,
  init() {},
  material() {
    return new THREE.ShaderMaterial({
      uniforms: {uColor: {value: new THREE.Color()}, uLevel: {value: 0}, uHaze: {value: 0.4},
        uLen: {value: BEAM_LEN}, uBack: {value: -100}},
      vertexShader: this.vert, fragmentShader: this.frag,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
    });
  },
  cone(rStart, angleDeg, segs) {
    const rEnd = rStart + Math.tan(Math.min(80, angleDeg) * DEG / 2) * BEAM_LEN;
    const geo = new THREE.CylinderGeometry(rStart, rEnd, BEAM_LEN, segs || 28, 1, true);
    geo.translate(0, -BEAM_LEN / 2, 0);
    geo.rotateX(-Math.PI / 2);      // narrow end at the lens, pointing along +Z
    return geo;
  },
};

let glowTex = null, poolTex = null;
function radialTexture(stops) {
  return canvasTexture(128, 128, (g, w) => {
    const grd = g.createRadialGradient(w / 2, w / 2, 0, w / 2, w / 2, w / 2);
    stops.forEach(([o, c]) => grd.addColorStop(o, c));
    g.fillStyle = grd; g.fillRect(0, 0, w, w);
  });
}

// ---------------------------------------------------------------------------- fog
const fogFX = {
  cap: 0, n: 0, points: null, data: null,
  init() {
    const tex = radialTexture([[0, "rgba(255,255,255,0.9)"], [0.4, "rgba(255,255,255,0.35)"], [1, "rgba(255,255,255,0)"]]);
    this.mat = new THREE.ShaderMaterial({
      uniforms: {uTex: {value: tex}, uScale: {value: 300}},
      vertexShader: `
        attribute float aSize; attribute float aAlpha; varying float vAlpha;
        uniform float uScale;
        void main() { vAlpha = aAlpha; vec4 mv = modelViewMatrix * vec4(position, 1.0);
          gl_PointSize = aSize * uScale / -mv.z; gl_Position = projectionMatrix * mv; }`,
      fragmentShader: `
        uniform sampler2D uTex; varying float vAlpha;
        void main() { vec4 t = texture2D(uTex, gl_PointCoord); gl_FragColor = vec4(vec3(0.62, 0.65, 0.7), t.a * vAlpha); }`,
      transparent: true, depthWrite: false,
    });
  },
  setCapacity(cap) {
    if (this.points) { scene.remove(this.points); this.points.geometry.dispose(); }
    this.cap = cap; this.n = 0;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(cap * 3), 3).setUsage(THREE.DynamicDrawUsage));
    geo.setAttribute("aSize", new THREE.BufferAttribute(new Float32Array(cap), 1).setUsage(THREE.DynamicDrawUsage));
    geo.setAttribute("aAlpha", new THREE.BufferAttribute(new Float32Array(cap), 1).setUsage(THREE.DynamicDrawUsage));
    this.vel = new Float32Array(cap * 3); this.age = new Float32Array(cap); this.life = new Float32Array(cap);
    this.points = new THREE.Points(geo, this.mat);
    this.points.frustumCulled = false;
    this.points.renderOrder = 2;
    scene.add(this.points);
  },
  emit(pos, dir, rate, dt) {
    const want = rate * dt;
    let k = Math.floor(want) + (Math.random() < want % 1 ? 1 : 0);
    const P = this.points.geometry.attributes.position.array;
    while (k-- > 0) {
      if (this.n >= this.cap) return;
      const i = this.n++;
      P[i * 3] = pos.x; P[i * 3 + 1] = pos.y; P[i * 3 + 2] = pos.z;
      const sp = 1.6 + Math.random() * 1.4;
      this.vel[i * 3] = dir.x * sp + (Math.random() - 0.5) * 0.5;
      this.vel[i * 3 + 1] = dir.y * sp + Math.random() * 0.25;
      this.vel[i * 3 + 2] = dir.z * sp + (Math.random() - 0.5) * 0.5;
      this.age[i] = 0; this.life[i] = 5 + Math.random() * 5;
    }
  },
  step(dt) {
    const g = this.points.geometry, P = g.attributes.position.array, S = g.attributes.aSize.array, A = g.attributes.aAlpha.array;
    for (let i = 0; i < this.n; i++) {
      this.age[i] += dt;
      if (this.age[i] >= this.life[i]) {      // swap in the last particle
        const j = --this.n;
        for (let c = 0; c < 3; c++) { P[i * 3 + c] = P[j * 3 + c]; this.vel[i * 3 + c] = this.vel[j * 3 + c]; }
        this.age[i] = this.age[j]; this.life[i] = this.life[j];
        i--; continue;
      }
      const drag = Math.exp(-dt * 0.9);
      this.vel[i * 3] *= drag; this.vel[i * 3 + 2] *= drag;
      this.vel[i * 3 + 1] = this.vel[i * 3 + 1] * drag + dt * 0.05;
      for (let c = 0; c < 3; c++) P[i * 3 + c] += this.vel[i * 3 + c] * dt;
      if (P[i * 3 + 1] < 0.1) P[i * 3 + 1] = 0.1;
      const t = this.age[i] / this.life[i];
      S[i] = 0.5 + t * 3.2;
      A[i] = Math.min(1, this.age[i] * 3) * (1 - t) * 0.22;
    }
    g.setDrawRange(0, this.n);
    g.attributes.position.needsUpdate = g.attributes.aSize.needsUpdate = g.attributes.aAlpha.needsUpdate = true;
  },
};

// ---------------------------------------------------------------------------- fixture models
function mesh(geo, mat, x, y, z) {
  const m = new THREE.Mesh(geo, mat);
  m.position.set(x || 0, y || 0, z || 0);
  return m;
}
function cylZ(r, len, mat, segs) {         // a cylinder lying along Z
  const g = new THREE.CylinderGeometry(r, r, len, segs || 32);
  g.rotateX(Math.PI / 2);
  return new THREE.Mesh(g, mat);
}
function lensMat() { return new THREE.MeshBasicMaterial({color: 0x000000, toneMapped: false}); }

// U-shaped bracket around a body of half-width w, hanging above (hung) or standing below.
function yoke(fx, w, reach, hung) {
  const s = hung ? 1 : -1;
  const arm = new THREE.BoxGeometry(0.025, reach, 0.045);
  [-1, 1].forEach(side => fx.root.add(mesh(arm, MAT.yoke, side * (w + 0.02), s * reach / 2, 0)));
  fx.root.add(mesh(new THREE.BoxGeometry(w * 2 + 0.07, 0.025, 0.06), MAT.yoke, 0, s * reach, 0));
  [-1, 1].forEach(side => {
    const k = new THREE.CylinderGeometry(0.03, 0.03, 0.03, 16); k.rotateZ(Math.PI / 2);
    fx.root.add(mesh(k, MAT.fins, side * (w + 0.045), 0, 0));
  });
  if (hung) {     // half-coupler clamp onto the truss chord
    fx.root.add(mesh(new THREE.BoxGeometry(0.05, 0.09, 0.05), MAT.fins, 0, reach + 0.06, 0));
  }
}

// Real sizes come from the library (OFL physical.dimensions: width, height, depth in mm).
// Without them each model uses a typical size for its kind.
function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
function dims(fx) {
  const s = fx.prof && fx.prof.shape && fx.prof.shape.size_mm;
  return s && s.length === 3 && s.every(v => v > 0) ? s.map(v => v / 1000) : null;
}
// How many LEDs the front shows, from a name like "7x18W" or "54 x 3W".
function ledCount(fx, def) {
  const m = /(\d+)\s*[x×]\s*\d+(?:\.\d+)?\s*w/i.exec((fx.prof && fx.prof.name) || "");
  return m ? clamp(+m[1], 1, 61) : def;
}
// LEDs in hex rings (1, 6, 12...), drawn as one instanced mesh lit with the lens colour.
function ledRings(parent, n, R, z, mat) {
  let rings = 0, cap = 1;
  while (cap < n) { rings++; cap += 6 * rings; }
  const pitch = rings ? R / (rings + 0.45) : R, r = rings ? pitch * 0.42 : R * 0.7;
  const pts = [[0, 0]];
  for (let k = 1; k <= rings; k++) for (let i = 0; i < 6 * k && pts.length < n; i++) {
    const a = i / (6 * k) * Math.PI * 2 + Math.PI / 6;
    pts.push([Math.cos(a) * k * pitch, Math.sin(a) * k * pitch]);
  }
  const im = new THREE.InstancedMesh(new THREE.CylinderGeometry(r, r, 0.012, 16).rotateX(Math.PI / 2), mat, pts.length);
  const m4 = new THREE.Matrix4();
  pts.forEach(([x, y], i) => im.setMatrixAt(i, m4.makeTranslation(x, y, z)));
  parent.add(im);
  return r;
}
// Moving heads come as three looks: a spot (gobo lens, about 15°), a wash (a face of LEDs,
// about 25°) and a beam (a big front lens, a tight 3-4° shaft).
function moverStyle(fx) {
  const n = ((fx.prof && fx.prof.name) || "").toLowerCase(), beam = fx.prof && fx.prof.shape && fx.prof.shape.beam;
  if (/\bwash|\bzoom|\bbee ?eye|\bk\d+\b/.test(n) || beam >= 22) return "wash";
  if ((/\bbeam\b|sharpy|\bhybrid/.test(n) && !/spot/.test(n)) || (beam && beam <= 6)) return "beam";
  return "spot";
}
const MOVER_BEAM = {spot: 15, wash: 25, beam: 3.5};
// Derbies throw a fan of narrow beams, a pair per LED colour, each lit by its own channel.
const DERBY_ROLES = ["red", "green", "blue", "white", "red", "green", "blue", "white"];
function derbyBeams(owner, parent, spread, r0) {
  owner.colorBeams = [];
  DERBY_ROLES.forEach((role, i) => {
    const mat = beamFX.material();
    const m = new THREE.Mesh(beamFX.cone(r0, 5, 10), mat);
    const row = i % 2, col = Math.floor(i / 2);
    m.rotation.y = ((col + 0.5) / 4 - 0.5) * spread * 0.9 * DEG;
    m.rotation.x = (row - 0.5) * spread * 0.35 * DEG;
    m.renderOrder = 3; m.frustumCulled = false;
    parent.add(m);
    owner.colorBeams.push({mat, role});
  });
}
const DERBY_RGB = {red: [1, 0.05, 0.05], green: [0.05, 1, 0.1], blue: [0.1, 0.2, 1], white: [1, 1, 1]};
function lightDerby(owner, mix, level, haze, boost) {
  const any = ["red", "green", "blue", "white"].some(k => k in mix);
  owner.colorBeams.forEach(({mat, role}) => {
    const lv = any ? (mix[role] || 0) : 1;
    mat.uniforms.uColor.value.setRGB(...DERBY_RGB[role]);
    mat.uniforms.uLevel.value = lv * level * boost;
    mat.uniforms.uHaze.value = haze;
    mat.uniforms.uBack.value = backZ();
  });
}

const BUILD = {
  par(fx, hung) {
    // A flat LED PAR: a short round body, LEDs in hex rings on a black plate. The SHEHDS
    // 7x18W is 179 mm across and 113 mm deep, plastic, with no fan or fins.
    const d = dims(fx);
    const r = (d ? clamp(d[0], 0.12, 0.42) : 0.2) / 2, depth = d ? clamp(d[2] * 0.8, 0.06, 0.35) : 0.12;
    fx.aim.add(cylZ(r, depth, MAT.body).translateZ(0.045 - depth / 2));
    fx.aim.add(cylZ(r * 0.8, 0.02, MAT.fins).translateZ(0.045 - depth - 0.005));      // rear cap with the display
    fx.aim.add(mesh(new THREE.BoxGeometry(r * 0.6, r * 0.22, 0.004), new THREE.MeshBasicMaterial({color: 0x8a1c1c, toneMapped: false}),
      0, -r * 0.25, 0.04 - depth - 0.016));
    const bezel = new THREE.Mesh(new THREE.TorusGeometry(r - 0.008, 0.01, 8, 40), MAT.fins);
    bezel.position.z = 0.045; fx.aim.add(bezel);
    fx.aim.add(cylZ(r - 0.016, 0.01, MAT.lensOff).translateZ(0.046));
    ledRings(fx.aim, ledCount(fx, 7), r - 0.025, 0.053, fx.lensMat);
    yoke(fx, r, r + 0.06, hung);
    fx.beamOrigins = [[0, 0, 0.06, r * 0.7]];
    fx.lensSize = r;
  },
  dimmer(fx, hung) {
    // A classic PAR can or spotlight: a long metal tube with barn doors.
    const d = dims(fx), r = (d ? clamp(d[0], 0.14, 0.4) : 0.26) / 2, len = d ? clamp(d[2], 0.15, 0.6) : 0.32;
    fx.aim.add(cylZ(r, len, MAT.body).translateZ(0.11 - len / 2));
    const lens = cylZ(r - 0.02, 0.01, fx.lensMat); lens.position.z = 0.105; fx.aim.add(lens);
    [-1, 1].forEach(s => {
      const dr = mesh(new THREE.BoxGeometry(r * 1.8, 0.005, 0.12), MAT.body, 0, s * (r + 0.03), 0.16);
      dr.rotation.x = s * 0.5; fx.aim.add(dr);
    });
    yoke(fx, r, r + 0.1, hung);
    fx.beamOrigins = [[0, 0, 0.11, r - 0.03]];
    fx.lensSize = r;
  },
  wash(fx, hung) {
    // A static LED wash or flood: a square body with a face of LEDs.
    const d = dims(fx), w = d ? clamp(d[0], 0.18, 0.6) : 0.32;
    fx.aim.add(mesh(new THREE.BoxGeometry(w, w, w * 0.5), MAT.body, 0, 0, 0.06 - w * 0.25));
    fx.aim.add(mesh(new THREE.BoxGeometry(w * 0.86, w * 0.86, 0.006), MAT.lensOff, 0, 0, 0.062));
    ledRings(fx.aim, ledCount(fx, 19), w * 0.4, 0.067, fx.lensMat);
    yoke(fx, w / 2, w * 0.75, hung);
    fx.beamOrigins = [[0, 0, 0.07, w * 0.35]];
    fx.lensSize = w * 0.45;
  },
  bar(fx, hung) {
    // An LED bar (wash bar, batten or pixel bar): a long slim body, a row of round lenses.
    const d = dims(fx), L = d ? clamp(d[0], 0.25, 2.5) : 1.0, hgt = d ? clamp(d[1], 0.05, 0.2) : 0.085;
    fx.aim.add(mesh(new THREE.BoxGeometry(L, hgt, 0.11), MAT.body, 0, 0, -0.01));
    [-1, 1].forEach(s => fx.aim.add(mesh(new THREE.BoxGeometry(0.03, hgt + 0.01, 0.12), MAT.fins, s * (L / 2 + 0.012), 0, -0.01)));
    fx.aim.add(mesh(new THREE.BoxGeometry(L - 0.04, hgt * 0.78, 0.006), MAT.lensOff, 0, 0, 0.046));
    if (fx.pixelMaterials.length) {
      addPixelLenses(fx, L, hgt * 0.7, 0.055);
    } else {
      const n = ledCount(fx, 9), pitch = (L - 0.08) / n, r = Math.min(pitch * 0.4, hgt * 0.32);
      const im = new THREE.InstancedMesh(new THREE.CylinderGeometry(r, r, 0.012, 18).rotateX(Math.PI / 2), fx.lensMat, n);
      const m4 = new THREE.Matrix4();
      for (let i = 0; i < n; i++) im.setMatrixAt(i, m4.makeTranslation(-L / 2 + 0.04 + pitch * (i + 0.5), 0, 0.05));
      fx.aim.add(im);
    }
    const foot = L / 2 - Math.min(0.08, L * 0.12);
    [-1, 1].forEach(s => {                       // feet / hanging brackets at the bar's ends
      fx.root.add(mesh(new THREE.BoxGeometry(0.02, 0.09, 0.08), MAT.yoke, s * foot, hung ? 0.07 : -0.07, 0));
      if (!hung) fx.root.add(mesh(new THREE.BoxGeometry(0.06, 0.012, 0.16), MAT.yoke, s * foot, -0.11, 0));
    });
    fx.beamOrigins = [[-L / 3, 0, 0.06, L / 8], [0, 0, 0.06, L / 8], [L / 3, 0, 0.06, L / 8]];
    fx.lensSize = Math.min(0.5, L / 2);
  },
  strobe(fx, hung) {
    // An LED strobe panel: a wide face that floods white.
    const d = dims(fx), w = d ? clamp(d[0], 0.2, 1.2) : 0.52, hgt = d ? clamp(d[1], 0.08, 0.5) : 0.2;
    fx.aim.add(mesh(new THREE.BoxGeometry(w, hgt, 0.13), MAT.body, 0, 0, -0.02));
    fx.aim.add(mesh(new THREE.BoxGeometry(w * 0.85, hgt * 0.55, 0.012), fx.lensMat, 0, 0, 0.05));
    yoke(fx, w / 2, hgt * 0.8, hung);
    fx.beamOrigins = [[0, 0, 0.06, w * 0.4]];
    fx.lensSize = w * 0.6; fx.beamScale = 0.35;
  },
  blinder(fx, hung) {
    // A blinder or flood: big warm cells in a grid (2-lite, 4-lite, 8-lite).
    const n = clamp(ledCount(fx, 4), 1, 8), cols = n <= 2 ? n : n <= 4 ? 2 : 4, rows = Math.ceil(n / cols);
    const cell = 0.2, w = cols * cell + 0.06, hgt = rows * cell + 0.06;
    fx.aim.add(mesh(new THREE.BoxGeometry(w, hgt, 0.16), MAT.body, 0, 0, -0.02));
    for (let i = 0; i < n; i++) {
      const x = ((i % cols) - (cols - 1) / 2) * cell, y = ((rows - 1) / 2 - Math.floor(i / cols)) * cell;
      fx.aim.add(cylZ(cell * 0.42, 0.012, fx.lensMat).translateX(x).translateY(y).translateZ(0.062));
      fx.aim.add(new THREE.Mesh(new THREE.TorusGeometry(cell * 0.44, 0.008, 6, 24), MAT.fins).translateX(x).translateY(y).translateZ(0.064));
    }
    yoke(fx, w / 2, hgt * 0.65, hung);
    fx.beamOrigins = [[0, 0, 0.07, Math.max(w, hgt) * 0.4]];
    fx.lensSize = Math.max(w, hgt) * 0.6; fx.beamScale = 0.5;
  },
  matrix(fx, hung) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.5, 0.5, 0.1), MAT.body, 0, 0, -0.02));
    if (fx.pixelMaterials.length) addPixelLenses(fx, 0.5, 0.5, 0.037);
    else for (let r = 0; r < 5; r++) for (let c = 0; c < 5; c++)
      fx.aim.add(mesh(new THREE.BoxGeometry(0.07, 0.07, 0.01), fx.lensMat, -0.18 + c * 0.09, -0.18 + r * 0.09, 0.035));
    yoke(fx, 0.26, 0.3, hung);
    fx.beamOrigins = [[0, 0, 0.04, 0.22]];
    fx.lensSize = 0.3; fx.beamScale = 0.4;
  },
  effect(fx, hung) {
    // A derby or moonflower: a box with a big domed lens throwing a fan of coloured beams.
    fx.aim.add(mesh(new THREE.BoxGeometry(0.3, 0.24, 0.2), MAT.body, 0, 0, -0.06));
    const dome = new THREE.SphereGeometry(0.11, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2).rotateX(Math.PI / 2);
    fx.aim.add(mesh(dome, MAT.glass, 0, 0, 0.04));
    fx.aim.add(cylZ(0.1, 0.01, fx.lensMat).translateZ(0.042));
    yoke(fx, 0.15, 0.2, hung);
    fx.beamOrigins = [];
    fx.spinner = new THREE.Group(); fx.spinner.position.z = 0.06; fx.aim.add(fx.spinner);
    derbyBeams(fx, fx.spinner, 110, 0.012);
    fx.lensSize = 0.1;
  },
  laser(fx, hung) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.28, 0.13, 0.26), MAT.body, 0, 0, -0.02));
    for (let i = 0; i < 5; i++) fx.aim.add(mesh(new THREE.BoxGeometry(0.006, 0.08, 0.2), MAT.fins, -0.11 + i * 0.012, 0, -0.03));
    const ap = cylZ(0.022, 0.01, fx.lensMat); ap.position.set(0.06, 0, 0.113); fx.aim.add(ap);
    fx.aim.add(mesh(new THREE.BoxGeometry(0.12, 0.08, 0.004), MAT.glass, 0.06, 0, 0.112));
    yoke(fx, 0.15, 0.12, hung);
    fx.beamOrigins = [];
    fx.laserFrom = new THREE.Vector3(0.06, 0, 0.12);
    fx.lensSize = 0.05;
  },
  fog(fx) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.3, 0.24, 0.5), MAT.body, 0, 0.12, -0.1));
    for (let i = 0; i < 4; i++) fx.aim.add(mesh(new THREE.BoxGeometry(0.31, 0.012, 0.06), MAT.fins, 0, 0.06 + i * 0.04, -0.3));
    fx.aim.add(cylZ(0.022, 0.1, MAT.fins).translateY(0.12).translateZ(0.2));
    fx.aim.add(mesh(new THREE.BoxGeometry(0.08, 0.03, 0.01), fx.lensMat, -0.08, 0.2, 0.152));
    fx.fogFrom = new THREE.Vector3(0, 0.12, 0.26);
    fx.beamOrigins = [];
    fx.lensSize = 0.03;
  },
  hazer(fx) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.42, 0.36, 0.3), MAT.body, 0, 0.18, 0));
    const grille = cylZ(0.12, 0.01, fx.lensMat); grille.position.set(0, 0.18, 0.152); fx.aim.add(grille);
    for (let i = 0; i < 3; i++) {
      const b = mesh(new THREE.BoxGeometry(0.22, 0.012, 0.005), MAT.fins, 0, 0.18, 0.16); b.rotation.z = i * Math.PI / 3; fx.aim.add(b);
    }
    [-1, 1].forEach(s => fx.aim.add(mesh(new THREE.BoxGeometry(0.025, 0.06, 0.03), MAT.yoke, s * 0.2, 0.39, 0)));   // carry handle
    fx.aim.add(mesh(new THREE.BoxGeometry(0.44, 0.025, 0.03), MAT.yoke, 0, 0.42, 0));
    [-1, 1].forEach(s => fx.aim.add(mesh(new THREE.BoxGeometry(0.05, 0.02, 0.28), MAT.bodyDark, s * 0.17, 0.01, 0)));    // feet
    fx.fogFrom = new THREE.Vector3(0, 0.18, 0.2);
    fx.beamOrigins = [];
    fx.lensSize = 0.03; fx.hazer = true;
  },
  moving_head(fx, hung) {
    // base -> pan (yoke) -> tilt (head). Hung heads are the same model upside down. Scaled to
    // the fixture's real height (the model is about 0.5 m tall).
    const style = moverStyle(fx), d = dims(fx);
    fx.defaultBeam = MOVER_BEAM[style];
    const flip = new THREE.Group(); if (hung) flip.rotation.z = Math.PI; fx.root.add(flip);
    flip.scale.setScalar(d ? clamp(d[1] / 0.5, 0.6, 1.6) : 1);
    flip.add(mesh(new THREE.BoxGeometry(0.38, 0.14, 0.3), MAT.body, 0, 0.07, 0));
    flip.add(mesh(new THREE.BoxGeometry(0.34, 0.012, 0.26), MAT.fins, 0, 0.145, 0));
    flip.add(mesh(new THREE.BoxGeometry(0.1, 0.035, 0.004), fx.lensMat2 = new THREE.MeshBasicMaterial({color: 0x2f7fe0, toneMapped: false}), 0.08, 0.075, 0.152));
    if (hung) fx.root.add(mesh(new THREE.BoxGeometry(0.05, 0.08, 0.05), MAT.fins, 0, 0.1, 0));
    const pan = new THREE.Group(); pan.position.y = 0.15; flip.add(pan);
    pan.add(mesh(new THREE.CylinderGeometry(0.08, 0.09, 0.03, 24), MAT.yoke, 0, 0.015, 0));
    const armX = style === "wash" ? 0.21 : 0.18;
    pan.add(mesh(new THREE.BoxGeometry(armX * 2 + 0.04, 0.05, 0.13), MAT.yoke, 0, 0.04, 0));
    [-1, 1].forEach(s => {                       // yoke arms with rounded tops and tilt hubs
      pan.add(mesh(new THREE.BoxGeometry(0.045, 0.26, 0.13), MAT.yoke, s * armX, 0.18, 0));
      pan.add(mesh(new THREE.CylinderGeometry(0.065, 0.065, 0.045, 24).rotateZ(Math.PI / 2), MAT.yoke, s * armX, 0.31, 0));
      pan.add(mesh(new THREE.CylinderGeometry(0.04, 0.04, 0.02, 20).rotateZ(Math.PI / 2), MAT.fins, s * (armX + 0.028), 0.31, 0));
    });
    const tilt = new THREE.Group(); tilt.position.y = 0.31; pan.add(tilt);
    const front = new THREE.Group(); front.rotation.x = -Math.PI / 2; tilt.add(front);
    if (style === "wash") {           // a short, wide head with a face of LEDs
      tilt.add(new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.15, 0.2, 32), MAT.body));
      front.position.y = 0.1;
      front.add(cylZ(0.165, 0.01, MAT.lensOff).translateZ(0.004));
      ledRings(front, ledCount(fx, 19), 0.14, 0.01, fx.lensMat);
      fx.beamOrigins = [[0, 0, 0.015, 0.13]];
      fx.lensSize = 0.16;
    } else if (style === "beam") {    // a slim head with a big front lens and a tight shaft
      tilt.add(new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.13, 0.3, 28), MAT.body));
      front.position.y = 0.15;
      front.add(cylZ(0.095, 0.02, MAT.glass).translateZ(0.01));
      front.add(cylZ(0.035, 0.012, fx.lensMat).translateZ(0.02));
      fx.beamOrigins = [[0, 0, 0.025, 0.03]];
      fx.lensSize = 0.06;
    } else {                          // a spot: gobo optics behind a round lens
      tilt.add(new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.13, 0.26, 28), MAT.body));
      tilt.add(mesh(new THREE.CylinderGeometry(0.1, 0.12, 0.06, 28), MAT.fins, 0, -0.15, 0));
      front.position.y = 0.13;
      front.add(cylZ(0.12, 0.03, MAT.body).translateZ(0.01));
      front.add(cylZ(0.1, 0.01, MAT.lensOff).translateZ(0.022));
      front.add(cylZ(0.075, 0.012, fx.lensMat).translateZ(0.026));
      front.add(new THREE.Mesh(new THREE.TorusGeometry(0.105, 0.014, 8, 32), MAT.fins).translateZ(0.026));
      fx.beamOrigins = [[0, 0, 0.035, 0.07]];
      fx.lensSize = 0.09;
    }
    fx.pan = pan; fx.tilt = tilt; fx.emit = front;
  },
  scanner(fx, hung) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.2, 0.2, 0.5), MAT.body, 0, 0, -0.15));
    const lens = cylZ(0.06, 0.01, fx.lensMat); lens.position.z = 0.1; fx.aim.add(lens);
    const mirror = new THREE.Group(); mirror.position.z = 0.17; fx.aim.add(mirror);
    const m = mesh(new THREE.BoxGeometry(0.13, 0.002, 0.16), MAT.mirror); m.rotation.x = Math.PI / 4; mirror.add(m);
    yoke(fx, 0.11, 0.2, hung);
    const emit = new THREE.Group(); emit.position.z = 0.17; fx.aim.add(emit);
    fx.scanEmit = emit; fx.emit = emit;
    fx.beamOrigins = [[0, 0, 0, 0.04]];
    fx.lensSize = 0.06;
  },
  generic(fx, hung) {
    fx.aim.add(mesh(new THREE.BoxGeometry(0.3, 0.26, 0.24), MAT.body, 0, 0, -0.03));
    const lens = cylZ(0.09, 0.01, fx.lensMat); lens.position.z = 0.095; fx.aim.add(lens);
    yoke(fx, 0.15, 0.24, hung);
    fx.beamOrigins = [[0, 0, 0.1, 0.07]];
    fx.lensSize = 0.1;
  },
};


// ---------------------------------------------------------------------------- multi-part bars
// A GigBAR-style fixture (PARs, derbies, spot heads, strobe LEDs and a laser on one T-bar
// stand) is drawn as that bar, with every part lit from its own channels ("Par 1 Red",
// "Derby 2 Blue", "Spot 1 Pan"...). Group channels ("Pars Red") drive every part of a type.
const PART_TYPES = [["derby", /^(derby|derbies|moon ?flowers?|kinta)\b/i], ["laser", /^lasers?\b/i],
  ["spot", /^(spots?|moving heads?|movers?|beams?)\b/i], ["strip", /^strips?\b/i],
  ["strobe", /^(strobes?|strobe leds?|uv|white)\b/i], ["par", /^(pars?|washes|wash)\b/i]];
const PART_COUNT = {par: 2, derby: 2, spot: 2, strobe: 1, laser: 1, strip: 0};
const COLOR_ROLES = ["red", "green", "blue", "white", "amber", "uv", "lime"];
function partType(text) { const hit = PART_TYPES.find(([, re]) => re.test(text.trim())); return hit ? hit[0] : null; }

const partsCache = {};
function partsOf(prof, mode) {
  if (!prof || !mode) return null;
  const key = prof.key + "|" + mode.name;
  if (key in partsCache) return partsCache[key];
  const named = new Map(), shared = {};
  mode.channels.forEach((c, i) => {
    const k = String(c.key || ""), m = k.match(/^([^\d]*?)\s*(\d+)\b/);
    const type = partType(m && m[1] ? m[1] : k);
    if (!type) return;
    if (m && m[1]) {
      const name = m[1].trim() + " " + m[2];
      if (!named.has(name)) named.set(name, {name, type, num: +m[2], ch: []});
      named.get(name).ch.push(i);
    } else (shared[type] = shared[type] || []).push(i);
  });
  const parts = [...named.values()];
  Object.entries(shared).forEach(([type, ch]) => {
    const mine = parts.filter(p => p.type === type);
    if (mine.length) mine.forEach(p => p.ch.push(...ch));
    else for (let n = 1; n <= Math.max(1, PART_COUNT[type]); n++) parts.push({name: type + " " + n, type, num: n, ch: ch.slice()});
  });
  // Only a real multi-part fixture: a GigBAR, or at least two PARs, derbies or heads.
  const lights = parts.filter(p => ["par", "derby", "spot"].includes(p.type)).length;
  return (partsCache[key] = /gig ?bar/i.test(prof.name || "") || lights >= 2 ? parts : null);
}

// Left to right: heads at the ends, then PARs, then derbies, with the laser and strobe
// LEDs in a centre unit, mirrored like the real bar. Strips run along the whole bar.
function partSlots(parts) {
  const left = [], right = [];
  ["spot", "par", "derby"].forEach(t => {
    const of = parts.filter(p => p.type === t).sort((a, b) => a.num - b.num), half = Math.ceil(of.length / 2);
    left.push(...of.slice(0, half));
    right.unshift(...of.slice(half));
  });
  const centre = parts.filter(p => p.type === "laser" || p.type === "strobe");
  return [...left, ...(centre.length ? [centre] : []), ...right];
}

function partLight(p, parent, origins, angle, lensSize) {
  p.lensSize = lensSize; p.beamAngle = angle; p.lit = 0; p.strobePh = Math.random();
  p.boost = clamp(Math.sqrt(20 / Math.max(1, angle || 20)), 0.6, 2.2);
  if (origins.length) {
    p.beamMat = beamFX.material();
    origins.forEach(([x, y, z, r]) => {
      const m = new THREE.Mesh(beamFX.cone(r, angle, 16), p.beamMat);
      m.position.set(x, y, z);
      m.renderOrder = 3; m.frustumCulled = false;
      parent.add(m);
    });
    // a soft pool where the beam lands, like the single fixtures
    p.pool = new THREE.Mesh(new THREE.CircleGeometry(1, 24), new THREE.MeshBasicMaterial({map: poolTex, color: 0x000000,
      blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, toneMapped: false}));
    p.pool.renderOrder = 1; p.pool.visible = false;
    scene.add(p.pool);
  }
  p.glow = new THREE.Sprite(new THREE.SpriteMaterial({map: glowTex, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, toneMapped: false}));
  p.glow.renderOrder = 4; p.glow.visible = false;
  p.glow.position.set(0, 0, origins.length ? origins[0][2] : 0.02);
  parent.add(p.glow);
}

// The GigBAR Move+ ILS, from Chauvet's data: a 1.1 m bar housing, 144 mm deep and 449 mm
// tall with its two spot heads (17°) standing on the ends. Its face carries the PARs (3 hex
// LEDs, 22°), the derbies (8 LEDs, 131° of coverage), and the centre unit with four white
// strobe LEDs (30°) around the RGB laser window (93° of coverage).
const GIGBAR = {L: 1.1, H: 0.15, D: 0.144};
const PART_BUILD = {
  par(fx, p, x, face) {
    p.aim = new THREE.Group(); p.aim.position.set(x, 0, GIGBAR.D / 2); face.add(p.aim);
    p.aim.add(new THREE.Mesh(new THREE.TorusGeometry(0.052, 0.008, 6, 24), MAT.fins));
    p.aim.add(cylZ(0.05, 0.006, MAT.lensOff).translateZ(0.002));
    ledRings(p.aim, 3, 0.04, 0.006, p.lensMat);
    partLight(p, p.aim, [[0, 0, 0.01, 0.035]], 22, 0.06);
  },
  derby(fx, p, x, face) {
    p.aim = new THREE.Group(); p.aim.position.set(x, 0, GIGBAR.D / 2); face.add(p.aim);
    const dome = new THREE.SphereGeometry(0.058, 18, 9, 0, Math.PI * 2, 0, Math.PI / 2).rotateX(Math.PI / 2);
    p.aim.add(mesh(dome, MAT.glass, 0, 0, 0.002));
    p.aim.add(cylZ(0.05, 0.006, p.lensMat).translateZ(0.004));
    p.spinner = new THREE.Group(); p.spinner.position.z = 0.02; p.aim.add(p.spinner);
    derbyBeams(p, p.spinner, 131, 0.008);
    partLight(p, p.aim, [], 0, 0.06);
  },
  spot(fx, p, x, face, top) {     // a spot head standing on the bar
    const base = new THREE.Group(); base.position.set(x, GIGBAR.H / 2, 0); top.add(base);
    base.add(mesh(new THREE.BoxGeometry(0.2, 0.05, 0.13), MAT.body, 0, 0.025, 0));
    p.pan = new THREE.Group(); p.pan.position.y = 0.05; base.add(p.pan);
    p.pan.add(mesh(new THREE.BoxGeometry(0.2, 0.025, 0.08), MAT.yoke, 0, 0.012, 0));
    [-1, 1].forEach(s => p.pan.add(mesh(new THREE.BoxGeometry(0.025, 0.17, 0.08), MAT.yoke, s * 0.09, 0.1, 0)));
    p.tilt = new THREE.Group(); p.tilt.position.y = 0.16; p.pan.add(p.tilt);
    p.tilt.add(new THREE.Mesh(new THREE.CylinderGeometry(0.065, 0.07, 0.17, 20), MAT.body));
    p.emit = new THREE.Group(); p.emit.rotation.x = -Math.PI / 2; p.emit.position.y = 0.085; p.tilt.add(p.emit);
    p.emit.add(cylZ(0.04, 0.008, p.lensMat));
    p.emit.add(new THREE.Mesh(new THREE.TorusGeometry(0.052, 0.008, 6, 20), MAT.fins));
    partLight(p, p.emit, [[0, 0, 0.006, 0.03]], 17, 0.05);
  },
  centre(fx, list, x, face) {
    const unit = new THREE.Group(); unit.position.set(x, 0, GIGBAR.D / 2); face.add(unit);
    unit.add(mesh(new THREE.BoxGeometry(0.2, GIGBAR.H * 0.8, 0.004), MAT.lensOff, 0, 0, 0.001));
    const strobes = list.filter(p => p.type === "strobe"), laser = list.find(p => p.type === "laser");
    strobes.forEach((p, i) => {
      const n = strobes.length, cols = n > 2 ? 2 : n, row = Math.floor(i / cols), col = i % cols;
      const g = new THREE.Group();
      g.position.set(laser ? (col ? 0.065 : -0.065) : (cols > 1 ? (col - (cols - 1) / 2) * 0.09 : 0), n > 2 ? (row ? -0.032 : 0.032) : 0, 0.004);
      unit.add(g);
      g.add(cylZ(n > 2 ? 0.022 : 0.035, 0.006, p.lensMat));
      p.aim = g;
      partLight(p, g, [], 30, 0.05);
    });
    if (laser) {
      unit.add(mesh(new THREE.BoxGeometry(0.05, 0.05, 0.004), MAT.glass, 0, 0, 0.004));
      unit.add(cylZ(0.01, 0.006, laser.lensMat).translateZ(0.006));
      laser.aim = unit; laser.root = fx.root;
      laser.laserFrom = new THREE.Vector3(0, 0, 0.01);
      laser.spread = 93;
      makeLaserLines(laser, 18);
    }
  },
};

function buildMultibar(fx, hung) {
  const {L, H, D} = GIGBAR, parts = fx.parts.map(p => Object.assign({}, p, {lensMat: lensMat()}));
  fx.parts = parts;
  // A truss-hung bar is the same bar upside down. The bar housing tilts on its bracket
  // (Tilt), and the heads ride on top of it.
  const flip = new THREE.Group(); if (hung) flip.rotation.z = Math.PI; fx.root.add(flip);
  flip.add(mesh(new THREE.BoxGeometry(0.06, 0.06, 0.06), MAT.fins, 0, -H / 2 - 0.02, 0));   // the stand bracket
  const body = new THREE.Group(); flip.add(body);
  fx.tiltGroup = body;
  body.add(mesh(new THREE.BoxGeometry(L, H, D), MAT.body));
  [-1, 1].forEach(s => body.add(mesh(new THREE.BoxGeometry(0.02, H + 0.01, D + 0.01), MAT.fins, s * L / 2, 0, 0)));
  body.add(mesh(new THREE.BoxGeometry(0.12, 0.03, 0.004), new THREE.MeshBasicMaterial({color: 0x2f7fe0, toneMapped: false}), 0, -H / 2 + 0.022, -D / 2 - 0.002));  // the rear LCD
  const heads = parts.filter(p => p.type === "spot").sort((a, b) => a.num - b.num);
  heads.forEach((p, i) => PART_BUILD.spot(fx, p, heads.length === 1 ? 0 : (i ? 1 : -1) * (L / 2 - 0.12), body, body));
  const front = parts.filter(p => p.type !== "spot" && p.type !== "strip");
  const slots = partSlots(front);
  const span = L - 0.12;
  slots.forEach((slot, i) => {
    const x = -span / 2 + span * (i + 0.5) / slots.length;
    if (Array.isArray(slot)) PART_BUILD.centre(fx, slot, x, body);
    else PART_BUILD[slot.type](fx, slot, x, body);
  });
  const strips = parts.filter(p => p.type === "strip").sort((a, b) => a.num - b.num);
  strips.forEach((p, i) => {      // pixel strip along the bottom of the face
    const w = (L - 0.06) / strips.length;
    p.aim = new THREE.Group(); p.aim.position.set(-L / 2 + 0.03 + w * (i + 0.5), -H / 2 + 0.012, D / 2 + 0.002); body.add(p.aim);
    p.aim.add(mesh(new THREE.BoxGeometry(w * 0.8, 0.016, 0.004), p.lensMat));
    partLight(p, p.aim, [], 0, 0.03);
  });
  fx.tiltSign = hung ? -1 : 1;
  setPartsTilt(fx, tiltOf(fx.f, fx.place.mount, true));
  fx.beamOrigins = [];
  fx.lensSize = 0.05;
}
function setPartsTilt(fx, deg) { fx.tiltGroup.rotation.x = deg * DEG * fx.tiltSign; }

function decodePart(p, m, frame, base) {
  const v = {};
  let level = 1, dim = false, additive = false, strobe = 0, wheel = null, pan = null, panF = 0, tilt = null, tiltF = 0;
  p.ch.forEach(i => {
    const c = m.channels[i], raw = frame[base + i] || 0, x = raw / 255;
    if (c.role === "intensity") { level *= x; dim = true; }
    else if (c.role === "strobe") { if (raw !== c.default) strobe = raw; }
    else if (c.role === "pan") pan = raw;
    else if (c.role === "pan_fine") panF = raw;
    else if (c.role === "tilt") tilt = raw;
    else if (c.role === "tilt_fine") tiltF = raw;
    else if (c.role === "color_wheel") (c.slots || []).forEach(sl => { if (raw >= sl[0] && raw <= sl[1]) wheel = sl[2]; });
    else if (COLOR_ROLES.includes(c.role)) { v[c.role] = Math.max(v[c.role] || 0, x); additive = true; }
  });
  let r = 0, g = 0, b = 0;
  if (additive) {
    r = (v.red || 0) + (v.white || 0) + (v.amber || 0) + (v.uv || 0) * 0.45 + (v.lime || 0) * 0.6;
    g = (v.green || 0) + (v.white || 0) + (v.amber || 0) * 0.62 + (v.lime || 0);
    b = (v.blue || 0) + (v.white || 0) + (v.uv || 0);
  } else if (dim) {               // a dimmer with no colour mix: white, or the colour wheel's slot
    r = g = b = 1;
    if (wheel) { const hx = parseInt(wheel.slice(1), 16); r = ((hx >> 16) & 255) / 255; g = ((hx >> 8) & 255) / 255; b = (hx & 255) / 255; }
  }
  const mx = Math.max(r, g, b, 1);
  return {r: r / mx, g: g / mx, b: b / mx, a: Math.min(1, Math.max(r, g, b)) * level, strobe, mix: v, level,
    pan: pan == null ? null : (pan * 256 + panF) / 65535, tilt: tilt == null ? null : (tilt * 256 + tiltF) / 65535};
}

function updateParts(fx, frame, killed, dt, t, haze) {
  const m = fx.mode, base = fx.f.address - 1;
  fx.parts.forEach(p => {
    if (p.type === "laser") {
      const info = (BW.state().lasers || []).find(l => l.id === fx.f.id);
      const on = !killed && !!frame && !!info && info.index != null && frame[base + info.index] !== info.off;
      if (p.laser) drawLaser(p, on, t);
      p.lensMat.color.setRGB(on ? 0.2 : 0.01, on ? 2 : 0.01, on ? 0.4 : 0.01);
      return;
    }
    const c = frame ? decodePart(p, m, frame, base) : {r: 0, g: 0, b: 0, a: 0, strobe: 0, pan: null, tilt: null, mix: {}, level: 0};
    let a = killed ? 0 : c.a;
    if (c.strobe && a > 0) {
      p.strobePh = (p.strobePh + dt * (2 + 16 * (c.strobe / 255))) % 1;
      if (p.strobePh > 0.28) a = 0;
    }
    p.lit = a > p.lit ? a : p.lit + (a - p.lit) * Math.min(1, dt * 30);
    const L = p.lit;
    p.lensMat.color.setRGB(c.r * (0.04 + L * 2.2), c.g * (0.04 + L * 2.2), c.b * (0.04 + L * 2.2));
    if (p.beamMat) {
      p.beamMat.uniforms.uColor.value.setRGB(c.r, c.g, c.b);
      p.beamMat.uniforms.uLevel.value = L * 0.8 * p.boost;
      p.beamMat.uniforms.uHaze.value = haze;
      p.beamMat.uniforms.uBack.value = backZ();
    }
    if (p.colorBeams) lightDerby(p, c.mix, killed || !a ? 0 : (a > 0 ? c.level : 0), haze, 0.9);
    p.glow.material.color.setRGB(c.r * L, c.g * L, c.b * L);
    const gs = p.lensSize * (1.6 + L * 3.5);
    p.glow.scale.set(gs, gs, 1);
    p.glow.visible = L > 0.01;
    if (p.pan && c.pan != null) {
      const shape = (fx.prof && fx.prof.shape) || {};
      p.pan.rotation.y = (c.pan - 0.5) * (shape.pan_max || 540) * DEG;
      p.tilt.rotation.x = (c.tilt == null ? 0 : (c.tilt - 0.5) * (shape.tilt_max || 180)) * DEG;
    }
    if (p.spinner) p.spinner.rotation.z += dt * (0.8 + L * 1.5);
    if (p.pool) updateLight(p, {r: c.r, g: c.g, b: c.b, a: L}, haze);
  });
}

// ---------------------------------------------------------------------------- placement
function kindOf(f) {
  const p = BW.profiles()[f.profile];
  return ICONS.kindOf(p);
}
function multiOf(f) { return partsOf(BW.profiles()[f.profile], BW.modeOf(f)); }
// A GigBAR-style bar comes on its own T-bar stand, so that's where it goes until placed.
function mountOf(f, kind) { return f.mount || (kind === "bar" && multiOf(f) ? "stand" : KIND[kind].mount); }
function placeOf(f, kind) {
  const mount = mountOf(f, kind);
  const X = (f.x - 0.5) * stage.width;
  let Z = (0.5 - f.y) * stage.depth, Y = 0;
  if (mount === "truss") { Z = trussZ() + 0.0; Y = stage.truss_height - 0.145 - (kind === "moving_head" ? 0.11 : 0.27); }
  else if (mount === "stand") Y = f.z == null ? 2.0 : f.z;
  else Y = kind === "moving_head" || kind === "fog" || kind === "hazer" ? 0 : 0.13;
  return {X, Y, Z, mount, hung: mount === "truss"};
}
// A GigBAR-style bar on its stand leans its face a little down at the floor.
function tiltOf(f, mount, multi) { return f.aim_tilt != null ? f.aim_tilt : multi && mount !== "truss" ? 10 : DEFAULT_TILT[mount]; }

function addPixelLenses(fx, width, height, front) {
  const pixels = fx.mode.pixels;
  const columns = Math.max(1, new Set(pixels.map(p => p.offset[0])).size);
  const rows = Math.max(1, new Set(pixels.map(p => p.offset[1])).size);
  const w = width / columns * 0.72, h = height / rows * 0.84;
  const geometry = new THREE.BoxGeometry(w, h, 0.012);
  for (let i = 0; i < pixels.length; i++) {
    const [x, y, z] = pixels[i].offset;
    fx.aim.add(mesh(geometry, fx.pixelMaterials[i], x * (width - w), y * (height - h), front + 0.06 * z));
  }
}

function makeFixture(f) {
  const kind = kindOf(f);
  const prof = BW.profiles()[f.profile] || null;
  const mode = BW.modeOf(f);
  const place = placeOf(f, kind);
  const pixels = mode?.pixels?.length > 1 ? mode.pixels : [];
  const fx = {f, kind, prof, mode, place, root: new THREE.Group(), aim: new THREE.Group(), lensMat: lensMat(), beams: [],
    pixelMaterials: pixels.map(() => lensMat()),
    pixelDimmers: new Set(pixels.map(p => p.slots.intensity)),
    lit: {r: 0, g: 0, b: 0, a: 0}, pan: null, tilt: null, emit: null, panAngle: 0, tiltAngle: 0, strobePh: Math.random()};
  fx.root.position.set(place.X, place.Y, place.Z);
  fx.root.rotation.y = -(f.aim_pan || 0) * DEG;
  fx.root.add(fx.aim);
  const parts = kind === "bar" ? multiOf(f) : null;
  const fixed = !KIND[kind].mover && kind !== "fog" && kind !== "hazer" && !parts;
  if (fixed) fx.aim.rotation.x = tiltOf(f, place.mount) * DEG;
  if (parts) { fx.parts = parts; buildMultibar(fx, place.hung); }
  else (BUILD[kind] || BUILD.generic)(fx, place.hung);
  // Pixels shown as a grid on the face, except where the model already has its own LEDs
  // (bars, matrices) or the lens sits on a moving head or a spinning derby.
  if (fx.pixelMaterials.length && !["bar", "matrix", "moving_head", "scanner", "effect"].includes(kind) && !parts)
    addPixelLenses(fx, 0.26, 0.18, 0.111);
  if (place.mount === "stand") {      // a stand pole down to the floor
    const gap = fx.parts ? 0.03 : 0.25;      // a multi-part bar sits right on top of its pole
    const top = place.Y - gap;
    if (top > 0.1) {
      const pole = mesh(new THREE.CylinderGeometry(fx.parts ? 0.025 : 0.018, fx.parts ? 0.03 : 0.022, top, 10), MAT.stand, 0, -gap - top / 2, 0);
      fx.root.add(pole);
      tripod(fx.root, 0, 0, 0.5);
      fx.root.children[fx.root.children.length - 3].position.y -= place.Y; // tripod legs sit on the floor
      fx.root.children[fx.root.children.length - 2].position.y -= place.Y;
      fx.root.children[fx.root.children.length - 1].position.y -= place.Y;
    }
  }

  // what the pointer grabs: the body only, measured before beams and glow are added
  fx.root.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(fx.root);
  const size = box.getSize(new THREE.Vector3()), center = box.getCenter(new THREE.Vector3());
  fx.proxy = new THREE.Mesh(new THREE.BoxGeometry(Math.max(0.35, size.x), Math.max(0.35, Math.min(size.y, 0.9)), Math.max(0.35, size.z)), MAT.proxy);
  fx.proxy.position.copy(fx.root.worldToLocal(place.mount === "stand" ? new THREE.Vector3(place.X, place.Y, place.Z) : center));
  fx.proxy.userData.fid = f.id;
  fx.root.add(fx.proxy);

  // beams
  const angle = (prof && prof.shape && prof.shape.beam) || fx.defaultBeam || KIND[kind].beam;
  // A tight beam concentrates its light, so it reads brighter in the haze than a wide wash.
  fx.beamBoost = clamp(Math.sqrt(20 / Math.max(1, angle)), 0.6, 2.2);
  if (fx.beamOrigins.length) {
    fx.beamMat = beamFX.material();
    fx.beamOrigins.forEach(([x, y, z, r, yaw, pitch, spin]) => {
      const m = new THREE.Mesh(beamFX.cone(r, angle, angle < 8 ? 12 : 24), fx.beamMat);
      m.position.set(x, y, z);
      if (yaw != null) { m.rotation.y = yaw * DEG; m.rotation.x = pitch * DEG; }
      m.renderOrder = 3;
      m.frustumCulled = false;
      (spin ? fx.spinner : (fx.emit || fx.aim)).add(m);
      fx.beams.push(m);
    });
  }
  fx.beamAngle = angle;

  // glow on the lens
  fx.glow = new THREE.Sprite(new THREE.SpriteMaterial({map: glowTex, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, toneMapped: false}));
  fx.glow.renderOrder = 4;
  (fx.emit || fx.aim).add(fx.glow);
  fx.glow.position.set(0, 0, (fx.beamOrigins[0] && fx.beamOrigins[0][2]) || 0.08);
  if (fx.laserFrom) fx.glow.position.copy(fx.laserFrom);

  // laser beams: straight lines out of the aperture, redrawn each frame
  if (kind === "laser") { fx.spread = 80; makeLaserLines(fx, 24); }

  // label
  fx.label = h("div", "s3-label");
  fx.label.appendChild(h("b", "", f.name));
  fx.label.appendChild(h("span", "", f.universe + "." + String(f.address).padStart(3, "0")));
  ui.labelsLayer.appendChild(fx.label);
  scene.add(fx.root);
  return fx;
}

// Light: a soft pool where each beam lands on the floor or back wall.
function addLighting(fx) {
  if (!fx.beams.length) return;
  fx.pool = new THREE.Mesh(new THREE.CircleGeometry(1, 32), new THREE.MeshBasicMaterial({map: poolTex, color: 0x000000,
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, toneMapped: false}));
  fx.pool.renderOrder = 1;
  scene.add(fx.pool);
}

// Laser lines, their dots and the parts' floor pools live in the scene, not under the
// fixture, so they go separately.
function dropLasers(fx) {
  [fx, ...(fx.parts || [])].forEach(o => {
    [o.laser, o.laserDots, o === fx ? null : o.pool].forEach(m => {
      if (m) { scene.remove(m); m.geometry.dispose(); m.material.dispose(); }
    });
  });
}
// Laser output: N lines from the aperture, and a dot where each one lands on the floor or
// the back wall, the way a real laser looks in a hazy room.
function makeLaserLines(o, N) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(N * 6), 3).setUsage(THREE.DynamicDrawUsage));
  geo.setAttribute("color", new THREE.BufferAttribute(new Float32Array(N * 6), 3).setUsage(THREE.DynamicDrawUsage));
  o.laser = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({vertexColors: true, blending: THREE.AdditiveBlending,
    transparent: true, depthWrite: false, toneMapped: false}));
  const dots = new THREE.BufferGeometry();
  dots.setAttribute("position", new THREE.BufferAttribute(new Float32Array(N * 3), 3).setUsage(THREE.DynamicDrawUsage));
  dots.setAttribute("color", new THREE.BufferAttribute(new Float32Array(N * 3), 3).setUsage(THREE.DynamicDrawUsage));
  o.laserDots = new THREE.Points(dots, new THREE.PointsMaterial({size: 0.07, vertexColors: true, blending: THREE.AdditiveBlending,
    transparent: true, depthWrite: false, toneMapped: false}));
  [o.laser, o.laserDots].forEach(m => { m.frustumCulled = false; m.visible = false; m.renderOrder = 5; scene.add(m); });
  o.laserN = N;
}
function clearFixtures() {
  fixtures.forEach(fx => {
    scene.remove(fx.root); disposeTree(fx.root);
    if (fx.pool) { scene.remove(fx.pool); fx.pool.geometry.dispose(); fx.pool.material.dispose(); }
    dropLasers(fx);
    fx.label.remove();
  });
  fixtures = []; byId = {};
}

function rebuild(force) {
  if (!inited) return;
  const st = BW.state();
  if (!st) return;
  if (dragging) { pendingRebuild = true; return; }
  const key = JSON.stringify([st.show.stage, st.show.fixtures, Object.keys(BW.profiles()).length]);
  if (!force && key === builtKey) { renderInspector(); return; }
  const stageChanged = !venue || JSON.stringify(st.show.stage) !== JSON.stringify(stage);
  builtKey = key;
  if (st.show.stage) stage = Object.assign({}, stage, st.show.stage);
  if (!glowTex) {
    glowTex = radialTexture([[0, "rgba(255,255,255,1)"], [0.12, "rgba(255,255,255,0.85)"], [0.35, "rgba(255,255,255,0.18)"], [1, "rgba(255,255,255,0)"]]);
    poolTex = radialTexture([[0, "rgba(255,255,255,0.9)"], [0.55, "rgba(255,255,255,0.5)"], [1, "rgba(255,255,255,0)"]]);
  }
  if (stageChanged) buildVenue();
  clearFixtures();
  st.show.fixtures.forEach(f => {
    const fx = makeFixture(f);
    addLighting(fx);
    fixtures.push(fx); byId[f.id] = fx;
  });
  if (selected && !byId[selected]) selected = null;
  ui.empty.hidden = fixtures.length > 0 || !!host;
  ui.help.hidden = fixtures.length === 0;
  renderOrder();
  renderInspector();
}
let pendingRebuild = false;

// ---------------------------------------------------------------------------- live DMX
const EMITTERS = new Set(["red", "green", "blue", "white", "amber", "uv", "lime"]);
function decodeFx(fx, frame) {
  const m = fx.mode;
  if (!m || !frame) return null;
  const base = fx.f.address - 1;
  const v = {};
  let globalLevel = 1;
  let strobe = 0, wheel = null, prog = 0, panC = null, panF = 0, tiltC = null, tiltF = 0, additive = false;
  m.channels.forEach((c, i) => {
    const raw = frame[base + i] || 0, x = raw / 255;
    if (c.role === "program") prog = raw;
    else if (c.role === "strobe" && raw !== c.default) strobe = raw;
    else if (c.role === "pan") panC = raw;
    else if (c.role === "pan_fine") panF = raw;
    else if (c.role === "tilt") tiltC = raw;
    else if (c.role === "tilt_fine") tiltF = raw;
    if (c.role === "intensity" && !fx.pixelDimmers.has(i)) globalLevel = x;
    if (EMITTERS.has(c.role)) additive = true;
    if (c.role === "color_wheel" && c.slots) c.slots.forEach(sl => { if (raw >= sl[0] && raw <= sl[1]) wheel = sl[2]; });
    v[c.role] = Math.max(v[c.role] || 0, x);
  });
  const out = {r: 0, g: 0, b: 0, a: 0, strobe, prog, fog: 0, laser: false, uv: v.uv || 0, mix: v,
    pan: panC == null ? null : (panC * 256 + panF) / 65535, tilt: tiltC == null ? null : (tiltC * 256 + tiltF) / 65535};
  if (fx.kind === "laser") {
    const info = (BW.state().lasers || []).find(l => l.id === fx.f.id);
    out.laser = !!(info && info.index != null && frame[base + info.index] !== info.off);
    return out;
  }
  if (fx.kind === "fog" || fx.kind === "hazer") {
    out.fog = "fog" in v ? v.fog : (v.intensity || 0);
    return out;
  }
  const level = ("intensity" in v) ? v.intensity : 1;
  let r = (v.red || 0) + (v.white || 0) + (v.amber || 0) + (v.uv || 0) * 0.45 + (v.lime || 0) * 0.6;
  let g = (v.green || 0) + (v.white || 0) + (v.amber || 0) * 0.62 + (v.lime || 0);
  let b = (v.blue || 0) + (v.white || 0) + (v.uv || 0);
  const emits = additive || "intensity" in v || "cyan" in v || "color_wheel" in v;
  if (!emits) return out;
  if (!additive) {
    r = 1 - (v.cyan || 0); g = 1 - (v.magenta || 0); b = 1 - (v.yellow || 0);
    if (wheel) {
      const hx = parseInt(wheel.slice(1), 16);
      r *= ((hx >> 16) & 255) / 255; g *= ((hx >> 8) & 255) / 255; b *= (hx & 255) / 255;
    }
  }
  const mx = Math.max(r, g, b, 1);
  out.r = r / mx; out.g = g / mx; out.b = b / mx;
  out.a = Math.min(1, Math.max(r, g, b)) * level;
  if (fx.pixelMaterials.length) {
    const addr = n => (frame[base + n] || 0) / 255;
    out.pixels = m.pixels.map(({slots}) => {
      const dim = globalLevel * (slots.intensity === undefined ? 1 : addr(slots.intensity));
      const white = addr(slots.white), amber = addr(slots.amber), uv = addr(slots.uv), lime = addr(slots.lime);
      return [addr(slots.red) + white + amber + uv * 0.45 + lime * 0.6,
        addr(slots.green) + white + amber * 0.62 + lime, addr(slots.blue) + white + uv]
        .map(v => Math.min(1, v) * dim);
    });
    const sum = out.pixels.reduce((total, p) => total.map((v, i) => v + p[i]), [0, 0, 0]);
    const peak = Math.max(...sum);
    [out.r, out.g, out.b] = peak ? sum.map(v => v / peak) : [0, 0, 0];
    out.a = peak / out.pixels.length;
  }
  return out;
}

const LASER_COLORS = [[1, 0.06, 0.1], [0.1, 1, 0.2], [0.15, 0.3, 1], [1, 0.9, 0.1], [0.1, 1, 1]];
function drawLaser(fx, on, t) {
  fx.laser.visible = fx.laserDots.visible = on;
  if (!on) return;
  const N = fx.laserN, P = fx.laser.geometry.attributes.position.array, C = fx.laser.geometry.attributes.color.array;
  const DP = fx.laserDots.geometry.attributes.position.array, DC = fx.laserDots.geometry.attributes.color.array;
  const fan = (fx.spread || 80) / 70, back = backZ();
  fx.root.updateMatrixWorld();
  const origin = fx.aim.localToWorld(fx.laserFrom.clone());
  const q = new THREE.Quaternion(); fx.aim.getWorldQuaternion(q);
  const scene_ = Math.floor(t / 2.4);           // its own sound show: a new pattern every couple of bars
  const pattern = scene_ % 3, col = LASER_COLORS[scene_ % LASER_COLORS.length], col2 = LASER_COLORS[(scene_ + 2) % LASER_COLORS.length];
  for (let i = 0; i < N; i++) {
    const k = i / (N - 1) - 0.5;
    let yaw, pitch;
    if (pattern === 0) { yaw = (k * 70 + Math.sin(t * 2.1) * 12) * fan; pitch = -8 + Math.sin(t * 3 + i) * 2; }
    else if (pattern === 1) { yaw = Math.sin(t * 1.4 + i * 0.7) * 35 * fan; pitch = -6 + Math.cos(t * 1.1 + i * 1.3) * 14; }
    else { yaw = k * 50 * fan; pitch = -14 + Math.sin(t * 4 + k * 6) * 10; }
    const d = new THREE.Vector3(Math.sin(yaw * DEG) * Math.cos(pitch * DEG), Math.sin(pitch * DEG), Math.cos(yaw * DEG) * Math.cos(pitch * DEG))
      .applyQuaternion(q);
    let len = 30;
    if (d.y < -0.001) len = Math.min(len, origin.y / -d.y);
    if (d.z < -0.001) len = Math.min(len, (origin.z - back) / -d.z);
    const end = origin.clone().addScaledVector(d, len);
    P.set([origin.x, origin.y, origin.z, end.x, end.y, end.z], i * 6);
    const c = i % 2 ? col : col2;
    C.set([c[0] * 3, c[1] * 3, c[2] * 3, c[0] * 0.3, c[1] * 0.3, c[2] * 0.3], i * 6);
    const hitSomething = len < 30;
    DP.set([end.x, end.y, end.z], i * 3);
    DC.set(hitSomething ? [c[0] * 2, c[1] * 2, c[2] * 2] : [0, 0, 0], i * 3);
  }
  fx.laser.geometry.attributes.position.needsUpdate = fx.laser.geometry.attributes.color.needsUpdate = true;
  fx.laserDots.geometry.attributes.position.needsUpdate = fx.laserDots.geometry.attributes.color.needsUpdate = true;
}

const hit = {floor: new THREE.Plane(new THREE.Vector3(0, 1, 0), 0), back: new THREE.Plane(new THREE.Vector3(0, 0, 1), 0)};
const ray = new THREE.Ray();
// Scratch objects for the frame loop: allocating these per fixture per frame made the
// garbage collector pause the stage every few seconds on a big rig.
const tmpPf = new THREE.Vector3(), tmpPb = new THREE.Vector3(), tmpCol = new THREE.Color();
const UP = new THREE.Vector3(0, 1, 0), BACK = new THREE.Vector3(0, 0, 1), FWD = new THREE.Vector3(0, 0, 1);
const tmpFog = new THREE.Vector3(), tmpFogDir = new THREE.Vector3(), litNow = {r: 0, g: 0, b: 0, a: 0};
const DARK = Object.freeze({r: 0, g: 0, b: 0, a: 0, strobe: 0, laser: false, fog: 0, pan: null, tilt: null});
function updateLight(fx, c, haze) {
  const em = fx.emit || fx.aim;
  if (fx.pool) {
    em.getWorldPosition(tmpV);
    em.getWorldDirection(tmpV2);              // +Z of the emitter = beam direction
  }
  if (fx.pool) {
    const col = tmpCol.setRGB(c.r, c.g, c.b);
    ray.set(tmpV, tmpV2);
    hit.back.constant = -backZ();
    const pf = ray.intersectPlane(hit.floor, tmpPf);
    const pb = ray.intersectPlane(hit.back, tmpPb);
    let p = pf, normal = UP;
    if (!p || (pb && pb.distanceTo(tmpV) < p.distanceTo(tmpV))) { p = pb; normal = BACK; }
    if (p && c.a > 0.01) {
      const dist = p.distanceTo(tmpV);
      const r = Math.max(0.15, Math.tan(fx.beamAngle * DEG / 2) * dist) * (fx.kind === "bar" ? 1.6 : 1);
      const cos = Math.max(0.25, Math.abs(normal.dot(tmpV2)));
      fx.pool.visible = true;
      fx.pool.position.copy(p).addScaledVector(normal, 0.01);
      fx.pool.quaternion.setFromUnitVectors(FWD, normal);
      fx.pool.scale.set(r / (normal.y ? 1 : 1), r / cos, 1);
      if (normal.y) {
        const yaw = Math.atan2(tmpV2.x, tmpV2.z);
        fx.pool.rotateZ(-yaw);
      }
      fx.pool.material.color.copy(col).multiplyScalar(c.a * 0.55 / Math.max(1, r * 0.6));
    } else fx.pool.visible = false;
  }
}

let lastDraw = 0;
function animate(now) {
  if (!running) return;
  requestAnimationFrame(animate);
  // A 120 Hz screen would draw every frame twice over; DMX frames arrive 25 times a second,
  // so 60 draws a second look the same and halve the work.
  if (now && now - lastDraw < 1000 / 64) return;
  lastDraw = now || 0;
  const dt = Math.min(0.1, clock.getDelta());
  const t = clock.elapsedTime;
  stepCamera(dt);
  controls.update();
  const frames = BW.frames();
  const st = BW.state();
  const killed = st && st.killed;
  let fogOut = 0, hazeWant = 0;
  const baseHaze = prefs.haze;
  const haze = Math.min(1.4, 0.05 + baseHaze * 0.95 + fogMass * 0.9 + hazeAir * 0.8);
  scene.fog.density = 0.02 + haze * 0.02;
  fixtures.forEach(fx => {
    if (fx.parts) { fx.glow.visible = false; updateParts(fx, frames[fx.f.universe], killed, dt, t, haze); return; }
    let c = decodeFx(fx, frames[fx.f.universe]) || DARK;
    if (killed && c !== DARK) { c.a = 0; c.laser = false; c.fog = 0; }   // decodeFx makes a fresh one
    // A fixture's own strobe channel flashes it faster than the frames arrive, so draw that here.
    let a = c.a;
    if (c.strobe && a > 0) {
      const hz = 2 + 16 * (c.strobe / 255);
      fx.strobePh = (fx.strobePh + dt * hz) % 1;
      if (fx.strobePh > 0.28) a = 0;
    }
    // smooth a touch so 25 fps frames don't look steppy, but keep hits sharp
    fx.lit.a = a > fx.lit.a ? a : fx.lit.a + (a - fx.lit.a) * Math.min(1, dt * 30);
    fx.lit.r = c.r; fx.lit.g = c.g; fx.lit.b = c.b;
    const L = fx.lit.a;
    fx.lensMat.color.setRGB(c.r * (0.04 + L * 2.2), c.g * (0.04 + L * 2.2), c.b * (0.04 + L * 2.2));
    fx.pixelMaterials.forEach((mat, index) => {
      const pixel = a > 0 && c.pixels ? c.pixels[index] : [0, 0, 0];
      mat.color.setRGB(pixel[0] * 2.2, pixel[1] * 2.2, pixel[2] * 2.2);
    });
    if (fx.beamMat) {
      fx.beamMat.uniforms.uColor.value.setRGB(c.r, c.g, c.b);
      fx.beamMat.uniforms.uLevel.value = L * (fx.beamScale || 1) * (fx.kind === "bar" ? 0.3 : 1) * fx.beamBoost;
      fx.beamMat.uniforms.uHaze.value = haze;
      fx.beamMat.uniforms.uBack.value = backZ();
    }
    fx.glow.material.color.setRGB(c.r * L, c.g * L, c.b * L);
    const gs = fx.lensSize * (1.6 + L * 3.5);
    fx.glow.scale.set(gs, gs, 1);
    fx.glow.visible = L > 0.01;
    // movers
    const spec = KIND[fx.kind];
    if (fx.pan && c.pan != null) {
      const pm = (fx.prof && fx.prof.shape && fx.prof.shape.pan_max) || spec.pan;
      const tm = (fx.prof && fx.prof.shape && fx.prof.shape.tilt_max) || spec.tilt;
      fx.pan.rotation.y = (c.pan - 0.5) * pm * DEG;
      fx.tilt.rotation.x = (c.tilt == null ? 0 : (c.tilt - 0.5) * tm) * DEG;
    }
    if (fx.scanEmit && c.pan != null) {
      fx.scanEmit.rotation.y = (c.pan - 0.5) * spec.pan * DEG;
      fx.scanEmit.rotation.x = ((c.tilt == null ? 0.5 : c.tilt) - 0.5) * spec.tilt * DEG + 0.4;
    }
    if (fx.spinner) fx.spinner.rotation.z += dt * (0.8 + L * 1.5);
    if (fx.colorBeams) lightDerby(fx, c.mix || {}, a > 0 && !killed ? ("intensity" in (c.mix || {}) ? c.mix.intensity : 1) : 0, haze, 0.9);
    if (fx.laser) drawLaser(fx, c.laser, t);
    if (fx.laser) fx.lensMat.color.setRGB(c.laser ? 0.2 : 0.01, c.laser ? 2 : 0.01, c.laser ? 0.4 : 0.01);
    if (fx.fogFrom) {
      fx.lensMat.color.setRGB(c.fog > 0.02 ? 2 : 0.02, c.fog > 0.02 ? 0.6 : 0.02, 0.02);
      if (c.fog > 0.02) {
        fogOut += c.fog * (fx.hazer ? 0.3 : 1);
        if (fx.hazer) hazeWant = Math.max(hazeWant, c.fog);
        fx.root.updateMatrixWorld();
        const p = fx.aim.localToWorld(tmpFog.copy(fx.fogFrom));
        const d = tmpFogDir.set(0, fx.hazer ? 0.5 : 0.08, 1).normalize().applyQuaternion(fx.aim.getWorldQuaternion(tmpQ));
        fogFX.emit(p, d, (fx.hazer ? 8 : 70) * c.fog, dt);
      }
    }
    litNow.r = c.r; litNow.g = c.g; litNow.b = c.b; litNow.a = L;
    updateLight(fx, litNow, haze);
  });
  fogMass = Math.min(1, fogMass * Math.exp(-dt / 90) + fogOut * dt * 0.03);
  // A running hazer fills the room over several seconds and the haze hangs on after it stops,
  // so every beam shows as a shaft, the way it does at a real gig.
  hazeAir += (hazeWant - hazeAir) * Math.min(1, dt / (hazeWant > hazeAir ? 8 : 30));
  fogFX.step(dt);
  if (prefs.labels) placeLabels();
  updateMarker();
  renderer.render(scene, camera);
  measure(dt);
}

// ---------------------------------------------------------------------------- performance
let fpsAcc = 0, fpsN = 0, slowFor = 0, fpsShown = 0;
function measure(dt) {
  fpsAcc += dt; fpsN++;
  if (fpsAcc >= 1) {
    const fps = fpsN / fpsAcc;
    fpsShown = fps;
    ui.fps.textContent = Math.round(fps) + " fps";
    fpsAcc = 0; fpsN = 0;
  }
}

// ---------------------------------------------------------------------------- labels
function placeLabels() {
  const w = ui.canvasBox.clientWidth, hgt = ui.canvasBox.clientHeight;
  fixtures.forEach(fx => {
    fx.root.getWorldPosition(tmpV);
    tmpV.y += fx.place.hung ? 0.42 : (fx.kind === "moving_head" ? 0.7 : fx.kind === "hazer" || fx.kind === "fog" ? 0.6 : fx.parts ? 0.58 : 0.38);
    tmpV.project(camera);
    const vis = tmpV.z < 1 && Math.abs(tmpV.x) < 1.1 && Math.abs(tmpV.y) < 1.1;
    // Only touch the DOM when something moved: a still camera then costs no style work.
    const tf = vis ? `translate(${((tmpV.x + 1) / 2 * w).toFixed(1)}px, ${((1 - tmpV.y) / 2 * hgt).toFixed(1)}px) translate(-50%, -100%)` : "";
    const sel = fx.f.id === selected;
    if (tf === fx.labelTf && sel === fx.labelSel) return;
    fx.labelTf = tf; fx.labelSel = sel;
    fx.label.style.display = vis ? "" : "none";
    if (vis) fx.label.style.transform = tf;
    fx.label.classList.toggle("sel", sel);
  });
}

// ---------------------------------------------------------------------------- point at
// A moving head can follow the music or point at a place: the DJ, the dance floor, over the
// crowd, the ceiling, a spot clicked on the floor, or a position you saved (beatwash/aim.py
// works out the pan and tilt). A second place makes it sweep slowly between the two.
const PLACES = [["DJ", "dj"], ["Dance floor", "floor"], ["Crowd", "crowd"], ["Ceiling", "ceiling"]];
let spotPick = null;          // {fid, which: "a" or "b"} while waiting for a click on the floor
let newPositions = null;      // the positions list to save with the next layout save
function savedPositions() { return newPositions || BW.state().show.positions || []; }
function placeTarget(name) {  // a place's or saved position's target, or null
  const p = PLACES.find(([n]) => n === name);
  if (p) return p[1];
  const s = savedPositions().find(q => q.name === name);
  return s ? s.a : null;
}
function aimOf(f) {
  const v = f.point_at;
  if (v && typeof v === "object") return v;
  if (!v) return null;
  const p = PLACES.find(([n]) => n === v);
  if (p) return {a: p[1]};
  return savedPositions().find(q => q.name === v) || null;
}
// The select's value for a target: "p:<name>" for a place, "spot" for a clicked spot.
function targetValue(t) {
  if (t == null) return "";
  if (typeof t === "string") { const p = PLACES.find(([, k]) => k === t); return p ? "p:" + p[0] : ""; }
  return "spot";
}
function setAim(fx, aim) {
  // A place with no sweep is saved by its name, so it still finds the DJ in another room.
  if (aim && aim.b == null && typeof aim.a === "string") aim = PLACES.find(([, k]) => k === aim.a)[0];
  fx.f.point_at = aim || "";
  commit(); renderInspector();
}
function placeSelect(label, value, withFollow, onPick) {
  const row = h("label", "s3-sl");
  row.appendChild(h("span", "bw-caption", label));
  const s = h("select", "bw-select");
  s.setAttribute("aria-label", label);
  const opt = (v, text) => { const o = h("option", "", text); o.value = v; s.appendChild(o); };
  opt("", withFollow ? "Follow the music" : "Stay on it");
  PLACES.forEach(([n]) => opt("p:" + n, n));
  savedPositions().filter(q => !withFollow ? q.b == null : true).forEach(q => opt("p:" + q.name, q.name));
  opt("spot", "A spot on the floor…");
  s.value = value;
  s.onchange = () => onPick(s.value);
  row.appendChild(s);
  return row;
}
function pointAt(box, fx) {
  const f = fx.f;
  const sec = h("div", "s3-is bw-panel");
  sec.appendChild(h("h3", "", "Point at"));
  const aim = aimOf(f);
  const named = typeof f.point_at === "string" && f.point_at && !PLACES.some(([n]) => n === f.point_at);
  const first = !aim ? "" : named ? "p:" + f.point_at : targetValue(aim.a);
  sec.appendChild(placeSelect("Point it at", first, true, v => {
    if (!v) { setAim(fx, null); return; }
    if (v === "spot") { startSpot(fx, "a"); return; }
    const name = v.slice(2);
    const saved = savedPositions().find(q => q.name === name);
    if (saved) { f.point_at = name; commit(); renderInspector(); return; }
    setAim(fx, Object.assign({a: placeTarget(name)}, aim && aim.b != null && !named ? {b: aim.b} : {}));
  }));
  if (aim && !named) {
    sec.appendChild(placeSelect("Sweep to", targetValue(aim.b), false, v => {
      if (v === "spot") { startSpot(fx, "b"); return; }
      setAim(fx, v ? {a: aim.a, b: placeTarget(v.slice(2))} : {a: aim.a});
    }));
  }
  const laser = (BW.state().lasers || []).some(l => l.id === f.id);
  sec.appendChild(h("p", "s3-note", !aim ? "It moves with the music. Pick a place to hold it there, or two to sweep between."
    : laser ? "This head has a laser: it won't point into the crowd until lasers are armed."
    : aim.b != null ? "It sweeps slowly between the two, whatever the music." : "It holds there, whatever the music."));
  if (aim && !named && typeof f.point_at === "object") {
    const row = h("div", "s3-save");
    const name = h("input", "bw-input"); name.placeholder = "Name, like Floor sweep"; name.maxLength = 40;
    name.setAttribute("aria-label", "Position name");
    const save = h("button", "bw-key small", "Save position");
    save.onclick = () => {
      const n = name.value.trim().replace(/\s+/g, " ");
      if (!n) { name.focus(); return; }
      if (PLACES.some(([p]) => p.toLowerCase() === n.toLowerCase())) { toast("That's a built-in place. Pick another name.", true); return; }
      const list = savedPositions().filter(q => q.name !== n);
      list.push(Object.assign({name: n, a: aim.a}, aim.b != null ? {b: aim.b} : {}));
      newPositions = list;
      f.point_at = n; commit(); renderInspector();
    };
    row.append(name, save);
    sec.appendChild(row);
  } else if (named) {
    const forget = h("button", "bw-key lo small", "Delete position");
    forget.onclick = () => {
      newPositions = savedPositions().filter(q => q.name !== f.point_at);
      fixtures.forEach(o => { if (o.f.point_at === f.point_at) o.f.point_at = ""; });
      commit(); renderInspector();
    };
    sec.appendChild(forget);
  }
  box.appendChild(sec);
}
function startSpot(fx, which) {
  spotPick = {fid: fx.f.id, which};
  ui.canvasBox.style.cursor = "crosshair";
  toast("Click the floor where it should point.");
}
function pickSpot(ev) {
  const sp = spotPick; spotPick = null;
  ui.canvasBox.style.cursor = "";
  aimRay(ev);
  const p = planeHit(new THREE.Plane(new THREE.Vector3(0, 1, 0), 0));
  const fx = byId[sp.fid];
  if (!p || !fx) { renderInspector(); return; }
  const spot = [+(p.x / stage.width + 0.5).toFixed(3), +(0.5 - p.z / stage.depth).toFixed(3), 0];
  const aim = aimOf(fx.f);
  setAim(fx, sp.which === "a" ? Object.assign({a: spot}, aim && aim.b != null ? {b: aim.b} : {})
    : {a: aim ? aim.a : spot, b: spot});
}

// ---------------------------------------------------------------------------- picking and dragging
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
let marker = null;
function aimRay(ev) {
  const r = renderer.domElement.getBoundingClientRect();
  pointer.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(pointer, camera);
  return r;
}
// The fixture under the pointer. A small fixture far up on the truss is a hard target for a
// finger, so with nothing directly under it, take the nearest fixture within a fingertip.
function pick(ev) {
  const r = aimRay(ev);
  const hits = raycaster.intersectObjects(fixtures.map(fx => fx.proxy), false);
  if (hits.length) return hits[0].object.userData.fid;
  let best = null, reach = ev.pointerType === "touch" ? 40 : 16;
  fixtures.forEach(fx => {
    fx.proxy.getWorldPosition(tmpV).project(camera);
    if (tmpV.z > 1) return;
    const d = Math.hypot(r.left + (tmpV.x + 1) / 2 * r.width - ev.clientX, r.top + (1 - tmpV.y) / 2 * r.height - ev.clientY);
    if (d < reach) { reach = d; best = fx.f.id; }
  });
  return best;
}
function planeHit(plane) {
  const p = new THREE.Vector3();
  return raycaster.ray.intersectPlane(plane, p) ? p : null;
}

function bindPointer() {
  const el = ui.canvasBox;
  let downAt = null;
  el.addEventListener("pointerdown", ev => {
    if (ev.button !== 0) return;
    if (spotPick) { pickSpot(ev); return; }
    const fid = pick(ev);
    downAt = {x: ev.clientX, y: ev.clientY, fid, t: performance.now()};
    if (!fid) return;
    // On a touch screen the first tap only picks a fixture, so a swipe to look around
    // never knocks a light out of place. Drag it once it's picked.
    const grab = ev.pointerType !== "touch" || fid === selected;
    select(fid);
    if (!prefs.edit || !grab) return;
    controls.enabled = false;           // this drag moves the fixture, not the camera
    const fx = byId[fid];
    fx.root.getWorldPosition(tmpV);
    const vertical = ev.shiftKey || ev.altKey;
    let plane;
    if (vertical) {
      const n = camera.getWorldDirection(new THREE.Vector3()).setY(0).normalize().negate();
      plane = new THREE.Plane().setFromNormalAndCoplanarPoint(n, tmpV);
    } else plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -tmpV.y);
    const start = planeHit(plane);
    dragging = {fid, plane, vertical, start, origin: tmpV.clone(), moved: false, f: Object.assign({}, fx.f)};
    el.setPointerCapture(ev.pointerId);
    ui.sec.classList.add("dragging");
  }, true);
  el.addEventListener("pointermove", ev => {
    if (!dragging) {
      if (ev.buttons === 0) el.style.cursor = pick(ev) ? (prefs.edit ? "grab" : "pointer") : "";
      return;
    }
    aimRay(ev);
    const p = planeHit(dragging.plane);
    if (!p || !dragging.start) return;
    const d = p.sub(dragging.start);
    if (!dragging.moved && d.length() < 0.03) return;
    dragging.moved = true;
    el.style.cursor = "grabbing";
    moveDragged(d, ev.altKey);
  });
  const end = ev => {
    const wasDrag = dragging;
    if (dragging) {
      controls.enabled = true;
      ui.sec.classList.remove("dragging");
      dragging = null;
      if (wasDrag.moved) commit(wasDrag.fid);
      else if (pendingRebuild) { pendingRebuild = false; rebuild(false); }
    }
    if (downAt && !downAt.fid && Math.hypot(ev.clientX - downAt.x, ev.clientY - downAt.y) < 4) select(null);
    downAt = null;
  };
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
  el.addEventListener("dblclick", ev => { const fid = pick(ev); if (fid) flash(fid); });
}

function snap(v, step) { return Math.round(v / step) * step; }

// Arrow keys nudge the picked fixture 10 cm (Shift: 50 cm), R turns it 45 degrees.
addEventListener("keydown", ev => {
  if (!running || host || !selected || !prefs.edit || dragging || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (ev.target && ev.target.closest && ev.target.closest("input, select, textarea, [contenteditable]")) return;
  const fx = byId[selected];
  if (!fx) return;
  const f = fx.f, step = ev.shiftKey ? 0.5 : 0.1;
  if (ev.key === "r" || ev.key === "R") {
    f.aim_pan = ((f.aim_pan || 0) + (ev.shiftKey ? -45 : 45) + 360) % 360;
    fx.root.rotation.y = -f.aim_pan * DEG;
  } else {
    const d = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[ev.key];
    if (!d) return;
    const W = stage.width, D = stage.depth;
    if (d[0]) f.x = +((Math.max(-W * 0.75, Math.min(W * 0.75, snap((f.x - 0.5) * W + d[0] * step, 0.01)))) / W + 0.5).toFixed(4);
    if (d[1] && fx.place.mount !== "truss") f.y = +(0.5 - Math.max(-D * 0.5, Math.min(D * 1.5, snap((0.5 - f.y) * D + d[1] * step, 0.01))) / D).toFixed(4);
    moveOne(fx);
  }
  ev.preventDefault();
  renderInspector();
  commit();
});
function moveDragged(d, free) {
  const fx = byId[dragging.fid], f = fx.f, base = dragging.f;
  const W = stage.width, D = stage.depth;
  const step = free ? 0.01 : 0.1;          // 10 cm, the floor grid's tenth; Alt moves freely
  if (dragging.vertical) {
    // raise or lower: floor fixtures pulled up go onto a stand
    const y0 = dragging.origin.y;
    const nz = Math.max(0, Math.min(6, snap(y0 + d.y, step)));
    if (fx.place.mount === "truss") return;
    if (nz < 0.25) { f.mount = "floor"; f.z = null; } else { f.mount = "stand"; f.z = +nz.toFixed(2); }
  } else {
    const X = Math.max(-W * 0.75, Math.min(W * 0.75, snap((base.x - 0.5) * W + d.x, step)));
    f.x = +(X / W + 0.5).toFixed(4);
    if (fx.place.mount !== "truss") {
      const Z = Math.max(-D * 0.5, Math.min(D * 1.5, snap((0.5 - base.y) * D + d.z, step)));
      f.y = +(0.5 - Z / D).toFixed(4);
    }
  }
  // move the model in place; the full rebuild happens after saving
  const place = placeOf(f, fx.kind);
  const remake = place.mount !== fx.place.mount || Math.abs(place.Y - fx.place.Y) > 1e-6 && place.mount === "stand";
  if (remake) {
    const sel = f.id;
    replaceFixture(fx);
    select(sel, true);
  } else {
    fx.place = place;
    fx.root.position.set(place.X, place.Y, place.Z);
  }
  renderInspector(true);
}

function replaceFixture(fx) {
  const i = fixtures.indexOf(fx);
  scene.remove(fx.root); disposeTree(fx.root); fx.label.remove();
  if (fx.pool) { scene.remove(fx.pool); }
  dropLasers(fx);
  const nf = makeFixture(fx.f);
  addLighting(nf);
  fixtures[i] = nf; byId[nf.f.id] = nf;
  return nf;
}

// The picked fixture is marked in the room: a ring on the floor under it and a dashed
// drop line up to it, in the interface's "selected" blue (--bw-blue).
function updateMarker() {
  const fx = byId[dragging ? dragging.fid : selected];
  if (!fx) { if (marker) marker.visible = false; return; }
  if (!marker) {
    marker = new THREE.Group();
    const lineGeo = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 1, 0)]);
    const line = new THREE.Line(lineGeo, new THREE.LineDashedMaterial({color: 0x2f7fe0, dashSize: 0.08, gapSize: 0.06, toneMapped: false}));
    line.computeLineDistances();
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.92, 1, 48), new THREE.MeshBasicMaterial({color: 0x2f7fe0, toneMapped: false}));
    ring.rotation.x = -Math.PI / 2; ring.position.y = 0.012;
    marker.add(line, ring);
    scene.add(marker);
  }
  marker.visible = true;
  fx.root.getWorldPosition(tmpV);
  marker.position.set(tmpV.x, 0, tmpV.z);
  marker.children[0].scale.y = Math.max(0.01, tmpV.y);
  const r = Math.max(0.3, fx.proxy.geometry.parameters.width / 2 + 0.08);
  marker.children[1].scale.set(r, r, 1);
}

function select(fid, quiet) {
  selected = fid;
  if (!quiet) renderInspector();
}

// ---------------------------------------------------------------------------- saving
let saveTimer = 0;
function commit() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 150);
}
function save() {
  const st = BW.state();
  const mine = {}; fixtures.forEach(fx => { mine[fx.f.id] = fx.f; });
  const list = st.show.fixtures.map(f => {
    const m = mine[f.id];
    if (!m) return f;
    return Object.assign({}, f, {x: m.x, y: m.y, mount: m.mount || "", z: m.z == null ? null : m.z,
      aim_pan: m.aim_pan || 0, aim_tilt: m.aim_tilt == null ? null : m.aim_tilt, point_at: m.point_at || ""});
  });
  const positions = newPositions;
  BW.saveLayout(list, stage, positions).then(r => {
    if (newPositions === positions) newPositions = null;      // the show has them now
    if (r && r.ok === false) toast("Not saved: " + (r.issues || []).map(i => i.message).join("; "), true);
    else toast("Saved. Chases now run in this order.");
  }).catch(() => toast("Couldn't reach Beatwash to save. Your move will be lost if you reload.", true));
}

function flash(fid) {
  const st = BW.state();
  const on = st.identify === fid ? null : fid;
  BW.identify(on);
}

// ---------------------------------------------------------------------------- inspector
function renderOrder() {
  if (!ui) return;
  const ord = BW.ordered().filter(f => !["laser", "fog", "hazer"].includes(kindOf(f)));
  ui.order.textContent = "";
  if (ord.length) ui.order.appendChild(h("span", "bw-caption", "Chase order, left to right"));
  ord.forEach((f, i) => {
    const b = h("button", "bw-pill" + (f.id === selected ? " blue" : ""), f.name);
    b.onclick = () => select(f.id);
    ui.order.appendChild(b);
  });
}

function seg(options, value, onPick, label) {
  const s = h("div", "s3-mount bw-keys");
  s.setAttribute("role", "group"); if (label) s.setAttribute("aria-label", label);
  options.forEach(([k, text]) => {
    const b = h("button", "bw-key small", text);
    b.setAttribute("aria-pressed", String(k === value));
    b.onclick = () => onPick(k);
    s.appendChild(b);
  });
  return s;
}
function slider(label, min, max, step, value, fmt, onInput, disabled) {
  const row = h("label", "s3-sl");
  const top = h("span", "s3-slh");
  top.append(h("span", "bw-caption", label), h("b", "", fmt(value)));
  const r = document.createElement("input");
  r.className = "bw-fader";
  r.type = "range"; r.min = min; r.max = max; r.step = step; r.value = value; r.disabled = !!disabled;
  r.oninput = () => { top.lastChild.textContent = fmt(+r.value); onInput(+r.value, false); };
  r.onchange = () => onInput(+r.value, true);
  row.append(top, r);
  return row;
}

let lastInspector = "";
function renderInspector(live) {
  if (!ui) return;
  renderOrder();
  const box = ui.insp;
  const fx = selected && byId[selected];
  if (live && fx) {      // while dragging: just refresh the readouts
    const p = box.querySelector("[data-pos]");
    if (p) p.textContent = posText(fx);
    return;
  }
  box.textContent = "";
  if (!fx) { renderRig(box); return; }
  const f = fx.f, kind = fx.kind, mount = fx.place.mount;
  const head = h("div", "s3-ih");
  head.appendChild(ICONS.node(kind, "lg"));
  const t = h("div", "");
  const what = fx.parts && fx.prof ? fx.prof.name : ICONS.label(kind);
  t.append(h("span", "bw-caption", what + " · " + (fx.prof ? fx.prof.manufacturer || "Custom" : "Unknown type")), h("h3", "", f.name));
  const fp = fx.mode ? fx.mode.channels.length : 0;
  t.appendChild(h("span", "s3-addr", "Universe " + f.universe + " · " + f.address + (fp > 1 ? "–" + (f.address + fp - 1) : "") + " · " + (fx.mode ? fx.mode.name : "unknown mode")));
  head.appendChild(t);
  const close = h("button", "bw-key lo small", "Back"); close.setAttribute("aria-label", "Back to the rig list"); close.onclick = () => select(null);
  head.appendChild(close);
  box.appendChild(head);

  const pos = h("p", "s3-pos", posText(fx)); pos.dataset.pos = "1";
  box.appendChild(pos);

  const sec = (title) => { const s = h("div", "s3-is bw-panel"); s.appendChild(h("h3", "", title)); box.appendChild(s); return s; };
  const where = sec("Where it is");
  where.appendChild(seg([["floor", "Floor"], ["stand", "Stand"], ["truss", "Truss"]], mount, k => {
    f.mount = k;
    if (k === "stand" && f.z == null) f.z = 2.0;
    if (k === "truss") f.y = stage.truss_y;
    rebuildOne(fx); commit();
  }, "Mounted on"));
  const lock = !prefs.edit;
  where.appendChild(slider("Left to right", -25, 125, 1, Math.round(f.x * 100), v => v + "%", (v, done) => {
    f.x = v / 100; moveOne(fx); if (done) commit();
  }, lock));
  if (mount !== "truss") where.appendChild(slider("Front to back", -100, 100, 1, Math.round(f.y * 100), v => v + "%", (v, done) => {
    f.y = v / 100; moveOne(fx); if (done) commit();
  }, lock));
  if (mount === "stand") where.appendChild(slider("Height", 0.5, 5, 0.05, f.z == null ? 2 : f.z, v => v.toFixed(2) + " m", (v, done) => {
    f.z = v; if (done) { rebuildOne(fx); commit(); } else moveOne(fx);
  }, lock));

  const aim = sec("Aim");
  aim.appendChild(slider("Facing", -180, 180, 5, ((f.aim_pan || 0) + 540) % 360 - 180, v => v === 0 ? "the room" : (v > 0 ? v + "° right" : -v + "° left"), (v, done) => {
    f.aim_pan = (v + 360) % 360; fx.root.rotation.y = -f.aim_pan * DEG; if (done) commit();
  }, lock));
  if (!KIND[kind].mover && kind !== "fog" && kind !== "hazer") {
    aim.appendChild(slider("Tilt", -90, 90, 5, tiltOf(f, mount, !!fx.parts), v => v === 0 ? "level" : (v > 0 ? v + "° down" : -v + "° up"), (v, done) => {
      f.aim_tilt = v;
      if (fx.parts) setPartsTilt(fx, v); else fx.aim.rotation.x = v * DEG;
      if (done) commit();
    }, lock));
  } else if (kind === "moving_head") {
    pointAt(box, fx);
  } else if (KIND[kind].mover) {
    aim.appendChild(h("p", "s3-note", "The engine moves this head with the music. Facing turns the whole fixture, the way you'd hang it."));
  }
  if (fx.parts && fx.parts.some(p => p.pan)) aim.appendChild(h("p", "s3-note", "Tilt aims the PARs and derbies. The engine moves the heads with the music."));

  if (kind === "laser") {
    const H = fx.place.Y;
    box.appendChild(h("p", H < 2.4 ? "s3-warn bw-banner" : "s3-note", H < 2.4
      ? "This laser sits below head height. Mount it on the truss or a stand above 2.4 m before arming lasers."
      : "Above head height. Lasers still only run when armed on the Live page."));
  }
  const acts = h("div", "s3-acts");
  const fl = h("button", "bw-key", "Flash");
  if (BW.state().identify === f.id) fl.classList.add("is-on", "is-blink");
  fl.onclick = () => { flash(f.id); setTimeout(() => renderInspector(), 120); };
  const reset = h("button", "bw-key lo", "Auto place");
  reset.title = "Put it back where Beatwash places this kind of fixture";
  reset.onclick = () => { f.mount = ""; f.z = null; f.aim_pan = 0; f.aim_tilt = null; rebuildOne(fx); commit(); };
  reset.disabled = lock;
  acts.append(fl, reset);
  box.appendChild(acts);
  lastInspector = f.id;
}

function posText(fx) {
  const p = placeOf(fx.f, fx.kind);
  const side = Math.abs(p.X) < 0.05 ? "centre" : (p.X < 0 ? (-p.X).toFixed(2) + " m left" : p.X.toFixed(2) + " m right");
  const where = p.mount === "truss" ? "on the truss" : (p.mount === "stand" ? "on a stand" : "on the floor");
  return `${side} · ${where} · ${p.Y.toFixed(2)} m up`;
}

function moveOne(fx) {
  fx.place = placeOf(fx.f, fx.kind);
  fx.root.position.set(fx.place.X, fx.place.Y, fx.place.Z);
  const p = ui.insp.querySelector("[data-pos]"); if (p) p.textContent = posText(fx);
}
function rebuildOne(fx) {
  replaceFixture(fx);
  renderInspector();
}

function renderRig(box) {
  const st = BW.state();
  const head = h("div", "s3-ih");
  const t = h("div", "");
  t.append(h("span", "bw-caption", st.show.name), h("h3", "", st.show.fixtures.length + " fixtures"));
  head.appendChild(t);
  box.appendChild(head);
  if (st.show.fixtures.length) box.appendChild(h("p", "s3-note", prefs.edit ? "Pick a fixture here or on the stage, then drag it to where it really is. Chases follow left to right." : "Turn on Move fixtures to place them."));
  const list = h("div", "s3-rig bw-list");
  list.setAttribute("role", "listbox"); list.setAttribute("aria-label", "Fixtures");
  BW.ordered().forEach(f => {
    const fx = byId[f.id]; if (!fx) return;
    const b = h("button", "", "");
    b.setAttribute("role", "option"); b.setAttribute("aria-selected", "false");
    const txt = h("span", "s3-rt");
    txt.append(h("b", "", f.name), h("span", "bw-caption", MOUNT_LABEL[fx.place.mount] + " · " + f.universe + "." + String(f.address).padStart(3, "0")));
    b.append(ICONS.node(fx.kind), txt);
    b.onclick = () => { select(f.id); focusOn(f.id); };
    list.appendChild(b);
  });
  box.appendChild(list);

  const room = h("div", "s3-is bw-panel");
  room.appendChild(h("h3", "", "Room"));
  const lock = !prefs.edit;
  const setStage = (k, v, done) => {
    stage[k] = v;
    if (done) {
      builtKey = ""; venue && scene.remove(venue); venue = null;
      buildVenue(); rebuild(true);
      setView(prefs.view, true);
      commit();
    }
  };
  room.appendChild(slider("Stage width", 3, 20, 0.5, stage.width, v => v.toFixed(1) + " m", (v, d) => setStage("width", v, d), lock));
  room.appendChild(slider("Stage depth", 2, 12, 0.5, stage.depth, v => v.toFixed(1) + " m", (v, d) => setStage("depth", v, d), lock));
  room.appendChild(slider("Truss height", 2, 6, 0.1, stage.truss_height, v => v.toFixed(1) + " m", (v, d) => setStage("truss_height", v, d), lock));
  room.appendChild(slider("Truss position", 0, 100, 5, Math.round(stage.truss_y * 100), v => v === 0 ? "front" : v === 100 ? "back" : v + "% back", (v, d) => setStage("truss_y", v / 100, d), lock));
  box.appendChild(room);
}

// ---------------------------------------------------------------------------- show / hide
function visible() { return host ? !!host.offsetParent : (location.hash || "#live").slice(1) === "stage"; }
function onView() {
  if (!visible()) { running = false; return; }
  if (!BW.state()) { setTimeout(onView, 200); return; }
  init();
  fitToWindow();
  resize();
  if (!running) { running = true; clock.getDelta(); animate(); }
}
addEventListener("hashchange", onView);
window.BeatwashStage = {
  // Show the stage inside ``el`` (the wizard's Place and Test steps, the effect editor).
  mount(el) {
    host = el;
    if (!BW.state()) { setTimeout(() => { if (host === el) window.BeatwashStage.mount(el); }, 200); return; }
    init();
    ui.sec.classList.add("is-borrowed");
    el.appendChild(ui.sec);
    onView();
  },
  unmount() {
    host = null;
    if (!ui) return;
    ui.sec.classList.remove("is-borrowed");
    root.appendChild(ui.sec);
    onView();
  },
  flash,
  // What the last frame cost the GPU, for checking the stage stays light on an iPad.
  stats() { return renderer ? {calls: renderer.info.render.calls, triangles: renderer.info.render.triangles, fps: Math.round(fpsShown)} : null; },
};
document.addEventListener("visibilitychange", () => {
  if (document.hidden) running = false; else onView();
});
onView();
