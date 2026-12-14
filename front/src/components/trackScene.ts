import * as T from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import type { DetailedCircuit } from '../assets/detailedCircuits';

const sampled = new Map<string, number[][]>();
function sample(d: string) {
  const cached = sampled.get(d);
  if (cached) return cached;
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', d);
  const length = path.getTotalLength(),
    count = Math.min(450, Math.ceil(length / 6));
  const points = Array.from({ length: count + 1 }, (_, i) => {
    const p = path.getPointAtLength((length * i) / count);
    return [p.x, p.y];
  });
  sampled.set(d, points);
  return points;
}

export function mount(
  host: HTMLElement,
  data: DetailedCircuit | null,
  outline: number[][],
  onError: () => void,
  preview = false,
) {
  const lines = data ? data.sectors.map(sample) : [outline];
  const box = new T.Box3().setFromPoints(lines.flat().map(([x, y]) => new T.Vector3(x, 0, y)));
  const center = box.getCenter(new T.Vector3()),
    scale = 10 / box.getSize(new T.Vector3()).length();
  const point = ([x, y]: number[], h = 0) => new T.Vector3((x - center.x) * scale, h, (y - center.z) * scale);
  const scene = new T.Scene(),
    camera = new T.PerspectiveCamera(42, 1, 0.015, 140);
  const small = host.clientWidth < 600 || navigator.hardwareConcurrency <= 4;
  const renderer = new T.WebGLRenderer({
    alpha: preview,
    antialias: preview || !small,
    powerPreference: 'low-power',
  });
  const canvas = renderer.domElement;
  canvas.addEventListener('webglcontextlost', onError);
  host.append(canvas);
  const controls = new OrbitControls(camera, canvas);
  controls.maxPolarAngle = Math.PI * 0.48;
  controls.minDistance = 0.5;
  controls.maxDistance = 40;
  controls.enablePan = false;
  const lamp = new T.DirectionalLight(0xffedd2, 2);
  lamp.position.set(-5, 12, -4);
  scene.add(lamp, new T.HemisphereLight(0xe4f0ff, 0x59748b, 1.8));
  const world = new T.Group();
  scene.add(world);
  function road(points: number[][], width: number, height: number, color: string) {
    const path = new T.CatmullRomCurve3(points.map((p) => point(p, height)));
    const geometry = new T.TubeGeometry(
      path,
      Math.max(20, points.length * (small ? 1 : 2)),
      width,
      small ? 5 : 8,
      false,
    );
    scene.add(new T.Mesh(geometry, new T.MeshStandardMaterial({ color, roughness: 0.65 })));
  }
  lines.forEach((line, i) => {
    road(line, preview ? 0.146 : 0.095, -0.09, '#414857');
    road(line, preview ? 0.102 : 0.055, 0.01, data ? ['#ec4899', '#ffbf24', '#38bdf8'][i] : '#f65645');
  });
  const lap = new T.CatmullRomCurve3(
    lines.flatMap((l) => l.slice(0, -1)).map((p) => point(p)),
    true,
  );
  lap.arcLengthDivisions = 1200;
  const base = new T.Mesh(
    new T.CylinderGeometry(6.6, 6.45, 0.22, 64),
    new T.MeshStandardMaterial({ color: '#34434a' }),
  );
  base.position.y = -0.29;
  world.add(base);
  const grid = new T.GridHelper(9, 18, 0x688695, 0x52646b);
  grid.position.y = -0.17;
  world.add(grid);
  const marker = new T.Mesh(new T.SphereGeometry(0.09, 12, 8), new T.MeshBasicMaterial({ color: 0xffffff }));
  scene.add(marker);
  const labels: { el: HTMLSpanElement; p: T.Vector3 }[] = [];
  function label(text: string, p: T.Vector3) {
    if (preview) return;
    const el = document.createElement('span');
    el.textContent = text;
    host.append(el);
    labels.push({ el, p });
  }
  if (data) {
    road(sample(data.pitLane), 0.025, 0.04, '#e1e6eb');
    for (const zone of data.zones)
      road(sample(zone.path), preview ? 0.04 : 0.025, preview ? 0.12 : 0.08, '#ff453a');
    for (const [detect, activate] of data.timing ?? [[data.detection, data.activation]]) {
      const dot = new T.Mesh(
        new T.SphereGeometry(0.083, 10, 8),
        new T.MeshBasicMaterial({ color: 0x00e99b }),
      );
      dot.position.copy(point(detect, 0.17));
      const ring = new T.Mesh(new T.TorusGeometry(0.093, 0.028, 6, 16), dot.material);
      ring.rotation.x = Math.PI / 2;
      ring.position.copy(point(activate, 0.17));
      scene.add(dot, ring);
    }
    for (const [n, x, y] of data.corners) label(String(n), point([x, y], 0.18));
    label('⚑', point(data.finish, 0.25));
    const stripe = new T.Mesh(
      new T.BoxGeometry(0.045, 0.04, 0.32),
      new T.MeshBasicMaterial({ color: 0xffffff }),
    );
    stripe.position.copy(point(data.finish, 0.08));
    stripe.rotation.y = (-data.finishAngle * Math.PI) / 180;
    scene.add(stripe);
    const pits = sample(data.pitLane);
    const buildings = new T.InstancedMesh(
      new T.BoxGeometry(0.085, 0.24, 0.14),
      new T.MeshStandardMaterial({ color: '#b2c2cf' }),
      16,
    );
    for (let i = 0; i < 16; i++) {
      const j = Math.floor(((i + 2) * pits.length) / 20);
      const p = point(pits[j]),
        dir = point(pits[j + 1])
          .sub(p)
          .normalize();
      const object = new T.Object3D();
      object.position.copy(p).addScaledVector(new T.Vector3(-dir.z, 0, dir.x), 0.19);
      object.rotation.y = -Math.atan2(dir.z, dir.x);
      object.updateMatrix();
      buildings.setMatrixAt(i, object.matrix);
    }
    world.add(buildings);
  }
  let frame = 0,
    last = 0,
    mode = '',
    time = 0,
    live = true,
    visible = true;
  function render() {
    if (!live || !visible) return;
    renderer.render(scene, camera);
    const w = host.clientWidth,
      h = host.clientHeight;
    const occupied: [number, number][] = [];
    for (const { el, p } of labels) {
      const v = p.clone().project(camera);
      el.hidden = v.z > 1 || v.z < -1 || mode === 'lap';
      if (el.hidden) continue;
      const x = ((v.x + 1) * w) / 2,
        y = ((1 - v.y) * h) / 2;
      if (x < 0 || y < 0 || x > w || y > h) {
        el.hidden = true;
        continue;
      }
      // Reserve a small screen-space circle per label, independent of orbit angle.
      let placed = false;
      for (let i = 0; i < 57; i++) {
        const r = i === 0 ? 0 : Math.ceil(i / 8) * 10;
        const a = (i * Math.PI) / 4;
        const u = x + r * Math.cos(a),
          v = y + r * Math.sin(a);
        if (
          u < 10 ||
          v < 10 ||
          u > w - 10 ||
          v > h - 10 ||
          occupied.some(([px, py]) => (px - u) ** 2 + (py - v) ** 2 < 420)
        )
          continue;
        occupied.push([u, v]);
        el.style.transform = 'translate(' + u + 'px,' + v + 'px) translate(-50%,-50%)';
        placed = true;
        break;
      }
      el.hidden = !placed;
    }
  }
  function animate(now: number) {
    if (!live || !visible || document.hidden) return;
    frame = requestAnimationFrame(animate);
    if (now - last < (small ? 32 : 16)) return;
    const dt = Math.min(0.06, (now - last) / 1000);
    last = now;
    time += dt;
    if (mode === 'orbit') {
      camera.position.applyAxisAngle(new T.Vector3(0, 1, 0), dt * 0.23);
      camera.lookAt(controls.target);
    } else if (mode === 'lap') {
      const u = (time / 48) % 1;
      marker.position.copy(lap.getPointAt(u));
      marker.position.y = 0.12;
      camera.position.copy(lap.getPointAt((u + 0.989) % 1));
      camera.position.y = 0.46;
      camera.lookAt(lap.getPointAt((u + 0.009) % 1));
    }
    render();
  }
  function resume() {
    cancelAnimationFrame(frame);
    if (['lap', 'orbit'].includes(mode)) animate(performance.now());
    else render();
  }
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    resume();
  });
  observer.observe(host);
  document.addEventListener('visibilitychange', resume);
  const resize = new ResizeObserver(() => {
    const w = host.clientWidth,
      h = host.clientHeight;
    if (!w || !h) return;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, small ? 1.25 : 1.75));
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    if (preview) {
      const size = box.getSize(new T.Vector3()).multiplyScalar(scale);
      const distance = 1.48 * Math.max(size.x / camera.aspect, size.z * 0.8) + size.z * 0.28;
      camera.position.set(0, distance * 0.71, distance * 0.71);
      camera.lookAt(controls.target);
    }
    camera.updateProjectionMatrix();
    render();
  });
  resize.observe(host);
  controls.addEventListener('change', render);
  return {
    change(view: string, night: boolean, detail: boolean) {
      scene.background = preview ? null : new T.Color(night ? '#101722' : '#dce7ec');
      lamp.intensity = night ? 1.3 : 2.7;
      world.visible = detail;
      if (mode !== view) {
        mode = view;
        controls.enabled = !preview && !['orbit', 'lap'].includes(mode);
        marker.visible = mode === 'lap';
        const corner = data?.corners.find(([n]) => 'turn' + n === view);
        const target = corner
          ? (data?.apex?.[corner[0] - 1] ?? corner.slice(1))
          : view === 'start'
            ? data?.finish
            : null;
        controls.target.copy(target ? point(target) : new T.Vector3());
        camera.zoom = 1;
        camera.updateProjectionMatrix();
        const distance = 14 / Math.min(1, host.clientWidth / host.clientHeight);
        camera.position
          .copy(controls.target)
          .add(
            target
              ? new T.Vector3(0, 2, 2)
              : view === 'top'
                ? new T.Vector3(0, distance, 0.001)
                : new T.Vector3(0, distance * 0.75, distance * 0.7),
          );
        controls.update();
      }
      resume();
    },
    zoom(factor: number) {
      camera.zoom = T.MathUtils.clamp(camera.zoom / factor, 0.55, 4);
      camera.updateProjectionMatrix();
      render();
    },
    dispose() {
      live = false;
      cancelAnimationFrame(frame);
      observer.disconnect();
      resize.disconnect();
      document.removeEventListener('visibilitychange', resume);
      canvas.removeEventListener('webglcontextlost', onError);
      controls.dispose();
      scene.traverse((o) => {
        if (o instanceof T.Mesh || o instanceof T.Line) {
          o.geometry.dispose();
          for (const material of [o.material].flat()) material.dispose();
          if (o instanceof T.InstancedMesh) o.dispose();
        }
      });
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
      labels.forEach(({ el }) => el.remove());
    },
  };
}
