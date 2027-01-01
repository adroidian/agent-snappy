/* Interactive 3D view for the judges exhibition.
 *
 * Self-contained: imports only the vendored three.module.js, reads a compact JSON model
 * (world-space positions, indices and a colour per part) and renders it with drag-to-orbit,
 * wheel/pinch zoom and a slow idle spin. No network calls beyond the same-origin assets.
 */
import * as THREE from './assets/vendor/three.module.js';

const modelCache = new Map();

async function loadModel(url) {
  if (!modelCache.has(url)) {
    modelCache.set(url, fetch(url).then((r) => {
      if (!r.ok) throw new Error('model ' + r.status);
      return r.json();
    }));
  }
  return modelCache.get(url);
}

/* The model is Z-up and printed upside down, so it is centred on the origin, optionally
 * turned upright, then converted to three.js Y-up. Centring first keeps every rotation
 * about the middle of the house, so it stays in frame while it turns. */
function buildModel(data, upright) {
  const centre = new THREE.Vector3(
    (data.bounds.min[0] + data.bounds.max[0]) / 2,
    (data.bounds.min[1] + data.bounds.max[1]) / 2,
    (data.bounds.min[2] + data.bounds.max[2]) / 2,
  );

  const turn = new THREE.Group();   // flips about the model's own horizontal axis
  for (const part of data.parts) {
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.Float32BufferAttribute(part.positions, 3));
    geom.setIndex(part.indices);
    const mat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(part.color),
      roughness: 0.55,
      metalness: 0.05,
      flatShading: true,
    });
    const mesh = new THREE.Mesh(geom, mat);
    mesh.position.copy(centre).multiplyScalar(-1);
    turn.add(mesh);
  }
  turn.rotation.x = upright ? Math.PI : 0;

  const root = new THREE.Group();   // Z-up -> Y-up
  root.add(turn);
  root.rotation.x = -Math.PI / 2;
  return { root, turn };
}

export async function mount(canvas, modelUrl, opts = {}) {
  const data = await loadModel(modelUrl);
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xffffff, 0x404854, 1.15));
  const key = new THREE.DirectionalLight(0xffffff, 1.5);
  key.position.set(1.2, 2.0, 1.4);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xffd6ec, 0.55);
  fill.position.set(-1.5, 0.8, -1.0);
  scene.add(fill);

  const upright = opts.flipped === false;
  const { root, turn } = buildModel(data, upright);
  scene.add(root);

  // Fit on the bounding sphere so the whole house is always in frame.
  const box = new THREE.Box3().setFromObject(root);
  const sphere = box.getBoundingSphere(new THREE.Sphere());
  const camera = new THREE.PerspectiveCamera(38, 1, 1, 8000);
  const fov = THREE.MathUtils.degToRad(camera.fov);
  const fitDist = (sphere.radius / Math.sin(fov / 2)) * 1.08;
  const target = sphere.center.clone();

  const state = { yaw: opts.yaw ?? 0.55, pitch: opts.pitch ?? 0.3, dist: fitDist, spin: true };

  function place() {
    const cp = Math.cos(state.pitch);
    camera.position.set(
      target.x + state.dist * cp * Math.sin(state.yaw),
      target.y + state.dist * Math.sin(state.pitch),
      target.z + state.dist * cp * Math.cos(state.yaw),
    );
    camera.lookAt(target);
  }

  function resize() {
    const w = canvas.clientWidth || 320;
    const h = canvas.clientHeight || 240;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }

  let raf = 0;

  function frame() {
    raf = requestAnimationFrame(frame);
    if (state.spin) state.yaw += 0.0045;
    place();
    renderer.render(scene, camera);
  }

  // Pointer orbit.
  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  canvas.style.touchAction = 'none';
  canvas.addEventListener('pointerdown', (e) => {
    dragging = true;
    state.spin = false;
    lastX = e.clientX;
    lastY = e.clientY;
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    state.yaw -= (e.clientX - lastX) * 0.008;
    state.pitch = Math.max(-1.2, Math.min(1.2, state.pitch + (e.clientY - lastY) * 0.008));
    lastX = e.clientX;
    lastY = e.clientY;
  });
  const endDrag = () => { dragging = false; };
  canvas.addEventListener('pointerup', endDrag);
  canvas.addEventListener('pointercancel', endDrag);
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    state.dist = Math.max(fitDist * 0.5, Math.min(fitDist * 2.2, state.dist * (e.deltaY > 0 ? 1.1 : 0.9)));
  }, { passive: false });

  resize();
  window.addEventListener('resize', resize);
  place();
  renderer.render(scene, camera);

  // Turn it over on screen when the card is the "flipped upside down" one.
  if (opts.animateFlip) {
    const from = Math.PI;
    const to = 0;
    const started = performance.now();
    const step = (now) => {
      const t = Math.min(1, (now - started) / 1500);
      const eased = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      turn.rotation.x = from + (to - from) * eased;
      if (t < 1) requestAnimationFrame(step);
    };
    turn.rotation.x = from;
    requestAnimationFrame(step);
  }

  raf = requestAnimationFrame(frame);


  return {
    dispose() {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', resize);
      renderer.dispose();
    },
  };
}

window.__snappy3D = { mount };
window.dispatchEvent(new CustomEvent('snappy3d-ready'));
