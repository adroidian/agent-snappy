
// Interactive 3D preview for Agent Snappy. Loaded lazily when a model preview is tapped.
import * as THREE from "./assets/vendor/three/three.module.js";
import { OrbitControls } from "./assets/vendor/three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "./assets/vendor/three/addons/loaders/GLTFLoader.js";

const cache = new Map();

export function createViewer(container) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  THREE.ColorManagement.enabled = true;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.NoToneMapping;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const canvas = renderer.domElement;
  canvas.style.cssText = "display:block;width:100%;height:100%;touch-action:none;";
  container.appendChild(canvas);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#fff3d0");
  const camera = new THREE.PerspectiveCamera(38, 1, 0.5, 20000);
  camera.up.set(0, 1, 0);

  scene.add(new THREE.HemisphereLight(0xffffff, 0xffffff, 0.65));
  const key = new THREE.DirectionalLight(0xffffff, 2.45);
  key.position.set(180, 420, 260);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  key.shadow.bias = -0.0004;
  key.shadow.normalBias = 0.6;
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xffffff, 0.30);
  fill.position.set(-260, 160, -180);
  scene.add(fill);

  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 1.1;
  controls.enablePan = true;
  controls.screenSpacePanning = true;
  controls.touches = { ONE: THREE.TOUCH.ROTATE, TWO: THREE.TOUCH.DOLLY_PAN };
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
  const stopAuto = () => { controls.autoRotate = false; userTouched = true; };
  controls.addEventListener("start", stopAuto);
  canvas.addEventListener("pointerdown", stopAuto, { passive: true });
  canvas.addEventListener("wheel", stopAuto, { passive: true });

  let model = null;
  let plate = null;
  let raf = 0;
  let disposed = false;
  let loadToken = 0;

  function resize() {
    const w = Math.max(1, container.clientWidth);
    const h = Math.max(1, container.clientHeight);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  let frameReady = null;
  let lastWidth = 0, lastHeight = 0;
  const ro = new ResizeObserver(() => {
    const w=container.clientWidth, h=container.clientHeight;
    if (frameReady && w && h && (w !== lastWidth || h !== lastHeight) && !userTouched) frame(frameReady);
    lastWidth=w; lastHeight=h;
  });
  ro.observe(container);
  resize();

  function clearModel() {
    if (model) {
      scene.remove(model);
      model.traverse((o) => {
        if (o.isMesh) {
          o.geometry.dispose();
          const mats = Array.isArray(o.material) ? o.material : [o.material];
          mats.forEach((m) => m && m.dispose());
        }
      });
      model = null;
    }
    if (plate) {
      scene.remove(plate);
      plate.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
      plate = null;
    }
  }

  function buildPlate(size) {
    const g = new THREE.Group();
    const span = Math.max(270, Math.ceil(size / 10) * 10 + 30);
    const base = new THREE.Mesh(
      new THREE.PlaneGeometry(span, span),
      new THREE.MeshStandardMaterial({ color: "#f6e7bd", roughness: 0.95, metalness: 0 })
    );
    base.rotation.x = -Math.PI / 2;
    base.position.y = -0.35;
    base.receiveShadow = true;
    g.add(base);
    const divisions = Math.round(span / 10);
    const grid = new THREE.GridHelper(span, divisions, 0xc9ad78, 0xdcc79a);
    grid.material.transparent = true;
    grid.material.opacity = 0.55;
    grid.position.y = 0;
    g.add(grid);
    const major = new THREE.GridHelper(span, Math.round(span / 50), 0xb3945f, 0xb3945f);
    major.material.transparent = true;
    major.material.opacity = 0.45;
    major.position.y = 0.05;
    g.add(major);
    // Front marker (-Y in printer space is +Z here): small pink tab on the front edge.
    const tab = new THREE.Mesh(new THREE.BoxGeometry(span * 0.12, 0.4, 3), new THREE.MeshStandardMaterial({ color: "#ff449a", roughness: 0.8 }));
    tab.position.set(0, 0.1, span / 2 + 1.5);
    g.add(tab);
    return g;
  }

  let userTouched = false;
  function frame(obj) {
    obj.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(obj);
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const radius = Math.max(size.x, size.y, size.z, 10) * 0.62;
    const dir = new THREE.Vector3(0.72, 0.52, 1).normalize();
    const points = [];
    for (const x of [box.min.x, box.max.x])
      for (const y of [box.min.y, box.max.y])
        for (const z of [box.min.z, box.max.z])
          points.push(new THREE.Vector3(x, y, z));

    // Include a narrow strip of build plate around the base.
    const pad = Math.max(size.x, size.z, 10) * 0.07;
    for (const x of [box.min.x - pad, box.max.x + pad])
      for (const z of [box.min.z - pad, box.max.z + pad])
        points.push(new THREE.Vector3(x, box.min.y, z));

    // Keep the whole model visible during the initial gentle auto-rotation.
    const all = [];
    for (const angle of [0, 0.35, 0.7, 1.05]) {
      for (const pt of points) {
        const q = pt.clone().sub(center);
        q.applyAxisAngle(new THREE.Vector3(0, 1, 0), angle);
        all.push(q.add(center));
      }
    }

    const target = center.clone();
    const right = new THREE.Vector3().crossVectors(camera.up, dir).normalize();
    const up = new THREE.Vector3().crossVectors(dir, right).normalize();
    const tanV = Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2);
    const tanH = tanV * camera.aspect;
    const limit = 1 / 1.2;

    function measure() {
      let loX=Infinity, hiX=-Infinity, loY=Infinity, hiY=-Infinity;
      camera.updateMatrixWorld(true);
      for (const pt of all) {
        const q=pt.clone().project(camera);
        loX=Math.min(loX,q.x); hiX=Math.max(hiX,q.x);
        loY=Math.min(loY,q.y); hiY=Math.max(hiY,q.y);
      }
      return {loX,hiX,loY,hiY};
    }
    function place(d) {
      camera.position.copy(target).addScaledVector(dir,d);
      camera.lookAt(target);
      camera.near=Math.max(0.1,d/100);
      camera.far=d*20+size.length()*4;
      camera.updateProjectionMatrix();
    }
    let dist=Math.max(size.length(),10)*2;
    for(let pass=0;pass<3;pass++){
      let lo=Math.max(size.length()*0.55,1), hi=Math.max(size.length()*12,100);
      for(let i=0;i<28;i++){
        const mid=(lo+hi)/2;
        place(mid);
        const m=measure();
        if(Math.max(Math.abs(m.loX),Math.abs(m.hiX),Math.abs(m.loY),Math.abs(m.hiY))<=limit) hi=mid;
        else lo=mid;
      }
      dist=hi;
      place(dist);
      const m=measure();
      target.addScaledVector(right,(m.loX+m.hiX)/2*dist*tanH);
      target.addScaledVector(up,(m.loY+m.hiY)/2*dist*tanV);
    }
    // Final fit after centering.
    {
      let lo=Math.max(size.length()*0.55,1), hi=Math.max(size.length()*12,100);
      for(let i=0;i<28;i++){
        const mid=(lo+hi)/2;
        place(mid);
        const m=measure();
        if(Math.max(Math.abs(m.loX),Math.abs(m.hiX),Math.abs(m.loY),Math.abs(m.hiY))<=limit) hi=mid;
        else lo=mid;
      }
      dist=hi;
      place(dist);
    }
    controls.target.copy(target);
    controls.minDistance = radius * 0.35;
    controls.maxDistance = dist * 3.2;
    controls.update();
    const ext = Math.max(size.x, size.y, size.z);
    key.shadow.camera.left = -ext; key.shadow.camera.right = ext;
    key.shadow.camera.top = ext; key.shadow.camera.bottom = -ext;
    key.shadow.camera.near = 1; key.shadow.camera.far = 2000;
    key.shadow.camera.updateProjectionMatrix();
    return size;
  }

  async function load(revision, options = {}) {
    const token = ++loadToken;
    let buf = cache.get(revision);
    if (!buf) {
      const resp = await fetch(revision);
      if (!resp.ok) throw new Error("Model unavailable (" + resp.status + ")");
      buf = await resp.arrayBuffer();
      cache.set(revision, buf);
    }
    const gltf = await new GLTFLoader().parseAsync(buf.slice(0), "");
    if (token !== loadToken || disposed) return null;
    clearModel();
    frameReady = null;
    model = gltf.scene;
    const slots = [];
    model.traverse((o) => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = true;
      if (!o.geometry.getAttribute("normal")) o.geometry.computeVertexNormals();
      const src = Array.isArray(o.material) ? o.material[0] : o.material;
      let nm = o.name || "";
      for (let node=o; node && !/slot\d/.test(nm); node=node.parent) {
        if (/slot\d/.test(node.name || "")) nm=node.name;
      }
      const m = /slot(\d)/.exec(nm);
      const slot = m ? Number(m[1]) : null;
      let hex = options.color || "#419DB9";
      const attr = o.geometry.getAttribute("color");
      if (options.mapped) {
        // The exporter stores these vertex colors as sRGB bytes.
        if (attr && attr.count) {
          const toByte = (v) => Math.round(Math.max(0,Math.min(1,v))*255);
          hex = "#" + [attr.getX(0),attr.getY(0),attr.getZ(0)].map(v=>toByte(v).toString(16).padStart(2,"0")).join("").toUpperCase();
        } else if (src && src.color) {
          hex = "#" + src.color.getHexString(THREE.SRGBColorSpace).toUpperCase();
        }
        // Use the slot colors saved with the model (corrected house map).
        if (hex === "#EF86B6") hex = "#D81B60";
        else if (hex === "#43A047") hex = "#39FF14";
        else if (hex === "#111111") hex = "#000000";
      }
      if (options.mapped && options.house) {
        // Saved house defaults: 1 silk pink, 2 neon green, 3 matte pink, 4 Starlight black.
        const houseColors = { 1: "#D81B60", 2: "#39FF14", 3: "#F55A7C", 4: "#000000" };
        if (houseColors[slot]) hex = houseColors[slot];
      }
      const color = new THREE.Color().setStyle(hex, THREE.SRGBColorSpace);
      const isSilk = options.mapped && (hex === "#D81B60" || (options.house && slot === 1));
      const isMatte = options.mapped && (hex === "#F55A7C" || (options.house && slot === 3));
      if (isSilk) {
        o.material = new THREE.MeshPhysicalMaterial({
          color, roughness: 0.30, metalness: 0.08, clearcoat: 0.65, clearcoatRoughness: 0.22,
          specularIntensity: 1, flatShading: true, vertexColors: false
        });
      } else if (isMatte) {
        color.lerp(new THREE.Color("#ffffff"), 0.06);
        o.material = new THREE.MeshStandardMaterial({
          color, roughness: 1, metalness: 0, flatShading: true, vertexColors: false,
          emissive: new THREE.Color(hex).multiplyScalar(0.10)
        });
      } else {
        o.material = new THREE.MeshStandardMaterial({ color, roughness: 0.82, metalness: 0, flatShading: true, vertexColors: false });
      }
      slots.push({ slot, color: hex });
    });
    if (options.primeTower) {
      // Footprint and height from the prepared plate 1 slice: centered on the 270 mm plate.
      const tower = new THREE.Mesh(
        new THREE.BoxGeometry(10, 240, 119.3),
        new THREE.MeshStandardMaterial({ color: "#F55A7C", roughness: 1, metalness: 0, flatShading: true })
      );
      tower.name = "prime-tower";
      tower.position.set(0, 120, 0);
      tower.castShadow = true;
      tower.receiveShadow = true;
      model.add(tower);
    }
    scene.add(model);
    const size = frame(model);
    frameReady = model;
    plate = buildPlate(Math.max(size.x, size.z));
    scene.add(plate);
    controls.autoRotate = true;
    return { slots, size: size.toArray() };
  }

  function tick() {
    if (disposed) return;
    raf = requestAnimationFrame(tick);
    controls.update();
    renderer.render(scene, camera);
  }
  tick();

  return {
    canvas,
    load,
    resize,
    dispose() {
      disposed = true;
      loadToken++;
      cancelAnimationFrame(raf);
      ro.disconnect();
      clearModel();
      controls.dispose();
      renderer.dispose();
      canvas.remove();
    },
  };
}

